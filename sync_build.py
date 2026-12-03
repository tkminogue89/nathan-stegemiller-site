#!/usr/bin/env python3
"""
Connector-free daily pipeline:
  1. Download the published-to-web CSV of the inventory spreadsheet
  2. Build data.json (resolving each piece's image)
  3. Run build.py to regenerate index.html

Image resolution per row:
  - if 'image_url' is given -> download once into images/library/<key>.jpg
  - elif 'ref' given and images/catalog/<NN>.jpg exists -> use that
  - else -> row skipped (logged)

Config: put the published CSV URL in config.json  ->  {"csv_url": "https://..."}
Run:    python3 sync_build.py
"""
import csv, io, json, os, re, sys, hashlib, subprocess, urllib.request

ROOT = os.path.dirname(os.path.abspath(__file__))
HTML = os.path.join(ROOT, "index.html")
LIB = os.path.join(ROOT, "images", "library")
os.makedirs(LIB, exist_ok=True)

def load_csv_url():
    cfg = os.path.join(ROOT, "config.json")
    if os.path.exists(cfg):
        u = json.load(open(cfg)).get("csv_url", "").strip()
        if u:
            return u
    u = os.environ.get("CSV_URL", "").strip()
    if u:
        return u
    sys.exit("No CSV URL. Add config.json {\"csv_url\": \"...\"} or set CSV_URL.")

def fetch(url):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read()

def norm(s):
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())

def drive_direct(url):
    """Turn a Google Drive share link into a direct-download URL."""
    m = re.search(r"/d/([A-Za-z0-9_-]+)", url) or re.search(r"[?&]id=([A-Za-z0-9_-]+)", url)
    if m and "drive.google" in url:
        return f"https://drive.google.com/uc?export=download&id={m.group(1)}"
    return url

def optimize(path):
    """Downscale/re-encode to <=1600px jpg if sips (macOS) or PIL is available."""
    try:
        subprocess.run(["sips", "-Z", "1600", "-s", "formatOptions", "80", path, "--out", path],
                       check=True, capture_output=True)
        return
    except Exception:
        pass
    try:
        from PIL import Image, ImageOps
        try:
            import pillow_heif  # enables HEIC/HEIF input if installed
            pillow_heif.register_heif_opener()
        except Exception:
            pass
        # apply the phone's EXIF rotation before re-saving (re-saving drops the tag)
        im = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
        im.thumbnail((1600, 1600))
        im.save(path, "JPEG", quality=80)
    except Exception as e:
        print(f"  (note: could not optimize {os.path.basename(path)}: {e})")

def ensure_image(row):
    ref = (row.get("ref") or "").strip()
    url = (row.get("image_url") or "").strip()
    if url:
        key = ref if ref else hashlib.md5(url.encode()).hexdigest()[:10]
        dest_rel = f"images/library/{key}.jpg"
        dest = os.path.join(ROOT, dest_rel)
        if not os.path.exists(dest):
            try:
                data = fetch(drive_direct(url))
                open(dest, "wb").write(data)
                optimize(dest)
                print(f"  downloaded image for ref/{key}")
            except Exception as e:
                print(f"  ! failed to download {url}: {e}")
                return None
        return dest_rel
    if ref:
        try:
            n = int(ref)
        except ValueError:
            return None
        # prefer a high-res art-<ref>.jpg if present (e.g. the hero), else catalog thumb
        for cand in (f"images/art-{n}.jpg", f"images/catalog/{n:02d}.jpg"):
            if os.path.exists(os.path.join(ROOT, cand)):
                return cand
    return None

def truthy(v):
    return str(v).strip().lower() in ("true", "yes", "1", "y", "x")

def esc_text(s):
    return (s or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

def linkify_ig(s):
    return esc_text(s).replace(
        "@natesteg.art",
        '<a href="https://www.instagram.com/natesteg.art/" target="_blank" rel="noopener">@natesteg.art&nbsp;↗</a>')

def apply_copy():
    """Read the Site Copy tab and inject each slot's text into data-copy elements."""
    cfg = os.path.join(ROOT, "config.json")
    url = ""
    if os.path.exists(cfg):
        url = json.load(open(cfg)).get("copy_csv_url", "").strip()
    if not url:
        print("No copy_csv_url set; skipping copy sync.")
        return
    rows = list(csv.reader(io.StringIO(fetch(url).decode("utf-8", "replace"))))
    hi = next((i for i, r in enumerate(rows) if r and norm(r[0]) == "slot"), None)
    if hi is None:
        print("Copy tab: no 'slot' header found; skipping copy sync.")
        return
    header = [norm(c) for c in rows[hi]]
    si, ti = header.index("slot"), (header.index("text") if "text" in header else len(rows[hi]) - 1)
    copy = {}
    for r in rows[hi + 1:]:
        if len(r) > si and r[si].strip():
            copy[r[si].strip()] = r[ti].strip() if len(r) > ti else ""

    html = open(HTML).read()
    applied, missing = 0, []
    for slot, text in copy.items():
        if not text:
            continue
        if slot == "about_body":
            paras = [esc_text(p.strip()) for p in re.split(r"\n\s*\n", text) if p.strip()]
            value = "\n          " + "\n          ".join(f"<p>{p}</p>" for p in paras) + "\n        "
        elif slot == "hero_headline":
            value = esc_text(text).replace("\n", "<br />") if "\n" in text else esc_text(text).replace(", ", ",<br />", 1)
        elif slot == "sale_note":
            value = linkify_ig(text)
        else:
            value = esc_text(text)
        pat = re.compile(r'(<(?P<tag>[a-zA-Z0-9]+)[^>]*\bdata-copy="' + re.escape(slot) + r'"[^>]*>).*?(</(?P=tag)>)', re.DOTALL)
        html, n = pat.subn(lambda m: m.group(1) + value + m.group(3), html, count=1)
        if n:
            applied += 1
        else:
            missing.append(slot)
    open(HTML, "w").write(html)
    print(f"Copy sync: applied {applied} slots." + (f" Missing in HTML: {missing}" if missing else ""))

def main():
    raw = fetch(load_csv_url()).decode("utf-8", "replace")
    rows = list(csv.reader(io.StringIO(raw)))
    # find header row (contains 'section' and ('ref' or 'image'))
    hdr_i = next((i for i, r in enumerate(rows)
                  if any(norm(c) == "section" for c in r)
                  and any(norm(c) in ("ref", "image", "imageurl") for c in r)), None)
    if hdr_i is None:
        sys.exit("Could not find header row (need 'section' + 'ref'/'image' columns).")
    header = [norm(c) for c in rows[hdr_i]]

    def col(row, *names):
        # match a header column whose normalized name starts with the target
        # (tolerates parenthetical notes like "regular_price (note: ...)")
        for n in names:
            for idx, h in enumerate(header):
                if h and h.startswith(n):
                    return row[idx].strip() if idx < len(row) else ""
        return ""

    data, skipped = [], []
    for i, r in enumerate(rows[hdr_i + 1:]):
        if not any(c.strip() for c in r):
            continue
        section = col(r, "section")
        if section.lower() not in ("hero", "gallery", "sale"):
            continue
        row = {
            "ref": col(r, "ref"),
            "image_url": col(r, "imageurl", "image"),
        }
        img = ensure_image(row)
        if not img:
            skipped.append(col(r, "ref") or col(r, "imageurl") or "?")
            continue
        # Rows lower in the sheet are newer. Without an explicit "order",
        # default to a value that sorts newer rows first (top of the
        # section) while still leaving room for manual low-number pins.
        order_val = col(r, "order")
        order = order_val if order_val else 9000 - i
        data.append({
            "ref": col(r, "ref"),
            "img": img,
            "section": section,
            "order": order,
            "dims": col(r, "dimensions", "dims"),
            "regular": col(r, "regularprice", "regular", "price"),
            "sale": col(r, "saleprice", "sale"),
            "on_sale": truthy(col(r, "onsale")),
            "status": col(r, "status") or "Available",
            "notes": col(r, "notes"),
        })

    json.dump(data, open(os.path.join(ROOT, "data.json"), "w"), indent=2, ensure_ascii=False)
    print(f"Wrote data.json: {len(data)} pieces. Skipped (no image): {skipped or 'none'}")
    subprocess.run([sys.executable, os.path.join(ROOT, "build.py")], check=True)
    apply_copy()

if __name__ == "__main__":
    main()
