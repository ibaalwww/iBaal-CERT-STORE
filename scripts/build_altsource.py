import json
import os
import plistlib
import re
import struct
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import zipfile
import zlib
from pathlib import Path

SOURCES_FILE = "sources.json"
OUTPUT_FILE = "apps.json"
DESC_CACHE_FILE = Path("repo_desc_cache.json")
ICONS_DIR = Path("icons")
MAX_RELEASES_PER_REPO = 10
MAX_DESC_LOOKUPS_PER_RUN = 30
PNG_SIG = b"\x89PNG\r\n\x1a\n"

REPO_REQ_RE = re.compile(
    r"github project request:\s*([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)", re.I
)

FOOTER_PROMO = (
    "\n\nNeed a certificate? \U0001f510\n"
    "\U0001f310 ibaal.my.id\n"
    "\U0001f4f1 WA: +62 853-5922-0642\n"
    "\u2708\ufe0f TG: @meugom"
)


def append_footer(text: str | None) -> str:
    base = (text or "").rstrip()
    if "ibaal.my.id" in base and "@meugom" in base:
        return base
    if "ibaal.my.id" in base:
        return base
    return f"{base}{FOOTER_PROMO}" if base else FOOTER_PROMO.lstrip("\n")


def load_desc_cache() -> dict[str, str]:
    if not DESC_CACHE_FILE.exists():
        return {}
    try:
        data = json.loads(DESC_CACHE_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_desc_cache(cache: dict[str, str]) -> None:
    try:
        DESC_CACHE_FILE.write_text(
            json.dumps(cache, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
    except Exception as e:
        print(f"[WARN] Gagal simpan {DESC_CACHE_FILE}: {e}")


def fetch_repo_description(
    owner_repo: str,
    token: str | None,
    cache: dict[str, str],
    budget: list[int],
) -> str:
    key = owner_repo.strip().rstrip(".").lower()
    if key in cache:
        return cache[key]
    if budget[0] <= 0:
        return ""
    budget[0] -= 1
    try:
        info = gh_api(f"https://api.github.com/repos/{owner_repo.rstrip('.')}", token)
        desc = (info.get("description") or "").strip()
    except Exception:
        desc = ""
    cache[key] = desc
    return desc


def resolve_original_description(
    item: dict,
    token: str | None,
    cache: dict[str, str],
    budget: list[int],
) -> str:
    desc = (item.get("localizedDescription") or item.get("description") or "").strip()
    match = REPO_REQ_RE.search(desc)
    if match:
        repo_desc = fetch_repo_description(match.group(1), token, cache, budget)
        if repo_desc:
            return repo_desc
    if desc:
        return desc
    dev = (item.get("developerName") or "").strip()
    name = (item.get("name") or "").strip()
    if "/" in dev and len(dev.split("/")) == 2:
        repo_desc = fetch_repo_description(dev, token, cache, budget)
        if repo_desc:
            return repo_desc
    return f"{name} by {dev}".strip()


def gh_api(url: str, token: str | None):
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "ibaal-altsource-builder",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"

    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_json(url: str, timeout: int = 30):
    headers = {
        "Accept": "application/json, text/plain, */*",
        "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15",
    }
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
        return json.loads(raw)


def download_bytes(url: str, token: str | None = None, timeout: int = 60) -> bytes:
    headers = {"User-Agent": "ibaal-altsource-builder"}
    if token and "api.github.com" in url:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def download_to_file(url: str, dest: Path, timeout: int = 180):
    req = urllib.request.Request(url, headers={"User-Agent": "ibaal-altsource-builder"})
    with urllib.request.urlopen(req, timeout=timeout) as resp, open(dest, "wb") as f:
        while True:
            chunk = resp.read(256 * 1024)
            if not chunk:
                break
            f.write(chunk)


def sanitize_id(text: str) -> str:
    return re.sub(r"[^a-zA-Z0-9]+", "", text).lower() or "app"


def sanitize_slug(text: str) -> str:
    return re.sub(r"[^a-zA-Z0-9._-]+", "-", text).strip("-").lower() or "app"


def clean_version(tag: str) -> str:
    v = (tag or "").strip().lstrip("vV")
    return v or "1.0"


def format_app_name(repo_name: str) -> str:
    return repo_name.capitalize() if repo_name.islower() else repo_name


def parse_png_chunks(data: bytes) -> list[tuple[bytes, bytes]]:
    if not data.startswith(PNG_SIG):
        return []
    pos = 8
    chunks = []
    while pos + 8 <= len(data):
        length, ctype = struct.unpack(">I4s", data[pos : pos + 8])
        end = pos + 8 + length
        if end + 4 > len(data):
            break
        cdata = data[pos + 8 : end]
        chunks.append((ctype, cdata))
        pos = end + 4
        if ctype == b"IEND":
            break
    return chunks


def get_png_size(data: bytes) -> tuple[int, int]:
    for ctype, cdata in parse_png_chunks(data):
        if ctype == b"IHDR" and len(cdata) >= 8:
            return struct.unpack(">II", cdata[:8])
    return (0, 0)


def make_png_chunk(ctype: bytes, cdata: bytes) -> bytes:
    crc = zlib.crc32(ctype + cdata) & 0xFFFFFFFF
    return struct.pack(">I", len(cdata)) + ctype + cdata + struct.pack(">I", crc)


def uncrush_cgbi_png(data: bytes) -> bytes:
    """Konversi PNG CgBI bawaan Xcode/iOS menjadi PNG standar RGBA."""
    chunks = parse_png_chunks(data)
    if not chunks:
        return data

    is_cgbi = any(ctype == b"CgBI" for ctype, _ in chunks)
    if not is_cgbi:
        return data

    ihdr = next((cdata for ctype, cdata in chunks if ctype == b"IHDR"), None)
    if not ihdr or len(ihdr) < 13:
        return data

    width, height, bit_depth, color_type, _, _, interlace = struct.unpack(">IIBBBBB", ihdr[:13])
    if bit_depth != 8 or interlace != 0 or color_type not in (2, 6):
        return data

    bpp = 4 if color_type == 6 else 3
    stride = width * bpp
    idat_raw = b"".join(cdata for ctype, cdata in chunks if ctype == b"IDAT")

    try:
        raw = zlib.decompress(idat_raw, -15)
    except Exception:
        return data

    if len(raw) < height * (1 + stride):
        return data

    prev = bytearray(stride)
    out = bytearray()

    for y in range(height):
        offset = y * (1 + stride)
        ftype = raw[offset]
        row = bytearray(raw[offset + 1 : offset + 1 + stride])

        if ftype == 1:
            for i in range(bpp, stride):
                row[i] = (row[i] + row[i - bpp]) & 0xFF
        elif ftype == 2:
            for i in range(stride):
                row[i] = (row[i] + prev[i]) & 0xFF
        elif ftype == 3:
            for i in range(stride):
                a = row[i - bpp] if i >= bpp else 0
                b = prev[i]
                row[i] = (row[i] + ((a + b) >> 1)) & 0xFF
        elif ftype == 4:
            for i in range(stride):
                a = row[i - bpp] if i >= bpp else 0
                b = prev[i]
                c = prev[i - bpp] if i >= bpp else 0
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                row[i] = (row[i] + pr) & 0xFF

        prev = row
        converted = bytearray(stride)

        if bpp == 4:
            for x in range(0, stride, 4):
                b, g, r, a = row[x], row[x + 1], row[x + 2], row[x + 3]
                if 0 < a < 255:
                    r = min(255, (r * 255 + (a >> 1)) // a)
                    g = min(255, (g * 255 + (a >> 1)) // a)
                    b = min(255, (b * 255 + (a >> 1)) // a)
                converted[x] = r
                converted[x + 1] = g
                converted[x + 2] = b
                converted[x + 3] = a
        else:
            for x in range(0, stride, 3):
                converted[x] = row[x + 2]
                converted[x + 1] = row[x + 1]
                converted[x + 2] = row[x]

        out.append(0)
        out.extend(converted)

    new_idat = zlib.compress(bytes(out), 6)
    return (
        PNG_SIG
        + make_png_chunk(b"IHDR", ihdr)
        + make_png_chunk(b"IDAT", new_idat)
        + make_png_chunk(b"IEND", b"")
    )


def extract_from_ipa(download_url: str) -> tuple[bytes | None, str | None]:
    """Ambil ikon resmi PNG dan CFBundleIdentifier langsung dari file .ipa."""
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".ipa", delete=False) as tmp:
            tmp_path = Path(tmp.name)

        download_to_file(download_url, tmp_path)

        with zipfile.ZipFile(tmp_path, "r") as zf:
            names = zf.namelist()
            plist_path = None
            app_prefix = None
            for n in names:
                parts = n.split("/")
                if (
                    len(parts) == 3
                    and parts[0] == "Payload"
                    and parts[1].endswith(".app")
                    and parts[2] == "Info.plist"
                ):
                    plist_path = n
                    app_prefix = f"Payload/{parts[1]}/"
                    break

            bundle_id = None
            icon_hints: list[str] = []

            if plist_path:
                try:
                    info = plistlib.loads(zf.read(plist_path))
                    bundle_id = info.get("CFBundleIdentifier")
                    for key in ("CFBundleIcons", "CFBundleIcons~ipad"):
                        primary = info.get(key, {}).get("CFBundlePrimaryIcon", {})
                        if isinstance(primary, dict):
                            icon_hints.extend(primary.get("CFBundleIconFiles") or [])
                            if primary.get("CFBundleIconName"):
                                icon_hints.append(primary["CFBundleIconName"])
                    icon_hints.extend(info.get("CFBundleIconFiles") or [])
                    if info.get("CFBundleIconFile"):
                        icon_hints.append(info["CFBundleIconFile"])
                except Exception:
                    pass

            if not app_prefix:
                return None, bundle_id

            png_candidates = [
                n
                for n in names
                if n.startswith(app_prefix)
                and "/" not in n[len(app_prefix) :]
                and n.lower().endswith(".png")
            ]

            best_png = None
            best_score = (-1, -1)
            hints_lower = [h.lower().removesuffix(".png") for h in icon_hints if isinstance(h, str)]

            for cand in png_candidates:
                fname = cand[len(app_prefix) :].lower()
                if any(bad in fname for bad in ("launch", "splash", "default", "dark", "tinted")):
                    continue

                priority = 0
                if any(fname.startswith(h) for h in hints_lower if h):
                    priority = 3
                elif "appicon" in fname:
                    priority = 2
                elif "icon" in fname:
                    priority = 1
                else:
                    continue

                raw_bytes = zf.read(cand)
                w, h = get_png_size(raw_bytes)
                if w < 40 or h < 40:
                    continue
                if abs(w - h) > max(w, h) * 0.15:
                    continue

                score = (priority, w * h)
                if score > best_score:
                    best_score = score
                    best_png = raw_bytes

            if best_png:
                return uncrush_cgbi_png(best_png), bundle_id
            return None, bundle_id
    except Exception as e:
        print(f"  [WARN] Gagal ekstrak IPA: {e}")
        return None, None
    finally:
        if tmp_path and tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def extract_icon_from_repo(source_repo: str, default_branch: str, token: str | None) -> bytes | None:
    """Fallback: cari AppIcon.appiconset / Icon.png langsung dari repo GitHub sumber."""
    try:
        tree_data = gh_api(
            f"https://api.github.com/repos/{source_repo}/git/trees/{default_branch}?recursive=1",
            token,
        )
    except Exception:
        return None

    tree = tree_data.get("tree", [])
    candidates = []

    for item in tree:
        if item.get("type") != "blob":
            continue
        path = item.get("path", "")
        pl = path.lower()
        if not pl.endswith(".png"):
            continue
        size = item.get("size", 0)
        if size < 1500:
            continue

        fname = pl.rsplit("/", 1)[-1]
        if any(bad in pl for bad in ("widget", "watch", "macos", "screenshot", "banner", "preview")):
            continue

        priority = 0
        if "appicon.appiconset/" in pl:
            if any(b in fname for b in ("dark", "tinted")):
                priority = 3
            else:
                priority = 5
        elif ".icon/assets/" in pl:
            priority = 4
        elif fname in ("appicon.png", "icon.png", "logo.png"):
            priority = 2
        elif "appicon" in fname:
            priority = 1
        else:
            continue

        candidates.append((priority, size, path))

    candidates.sort(reverse=True)
    for _, _, path in candidates[:5]:
        encoded_path = urllib.parse.quote(path, safe="/")
        raw_url = f"https://raw.githubusercontent.com/{source_repo}/{default_branch}/{encoded_path}"
        try:
            data = download_bytes(raw_url)
            w, h = get_png_size(data)
            if w >= 40 and h >= 40 and abs(w - h) <= max(w, h) * 0.2:
                return uncrush_cgbi_png(data)
        except Exception:
            continue

    return None


def load_existing_cache() -> dict[str, dict]:
    if not Path(OUTPUT_FILE).exists():
        return {}
    try:
        with open(OUTPUT_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        cache = {}
        for app in data.get("apps", []):
            key = f"{app.get('developerName', '')}/{app.get('name', '')}".lower()
            cache[key] = app
        return cache
    except Exception:
        return {}


def build_app_entry(
    source_repo: str,
    own_repo: str,
    token: str | None,
    existing_cache: dict[str, dict],
) -> dict | None:
    owner, repo_name = source_repo.split("/", 1)
    display_name = format_app_name(repo_name)
    slug = sanitize_slug(f"{owner}-{repo_name}")
    icon_file = ICONS_DIR / f"{slug}.png"

    repo_info = gh_api(f"https://api.github.com/repos/{source_repo}", token)
    repo_desc = (repo_info.get("description") or "").strip()
    default_branch = repo_info.get("default_branch") or "main"
    avatar_url = repo_info.get("owner", {}).get("avatar_url") or ""

    releases = gh_api(
        f"https://api.github.com/repos/{source_repo}/releases?per_page={MAX_RELEASES_PER_REPO}",
        token,
    )

    versions = []
    for rel in releases:
        if rel.get("draft"):
            continue

        assets = rel.get("assets", [])
        ipa_asset = next(
            (a for a in assets if a.get("name", "").lower().endswith(".ipa")),
            None,
        ) or next(
            (a for a in assets if a.get("name", "").lower().endswith(".tipa")),
            None,
        )

        if not ipa_asset:
            continue

        ver_str = clean_version(rel.get("tag_name") or rel.get("name") or "1.0")
        pub_date = rel.get("published_at") or rel.get("created_at") or ""
        changelog = (rel.get("body") or "").strip()

        versions.append(
            {
                "version": ver_str,
                "date": pub_date,
                "localizedDescription": changelog[:1000] if changelog else f"Release {ver_str}",
                "downloadURL": ipa_asset["browser_download_url"],
                "size": ipa_asset.get("size", 0),
            }
        )

    if not versions:
        print(f"[SKIP] {source_repo}: tidak ada file .ipa/.tipa")
        return None

    latest = versions[0]
    cache_key = f"{owner}/{display_name}".lower()
    cached = existing_cache.get(cache_key) or existing_cache.get(source_repo.lower())

    bundle_id = None
    icon_url = None

    if (
        cached
        and cached.get("version") == latest["version"]
        and icon_file.exists()
        and "/icons/" in (cached.get("iconURL") or "")
    ):
        icon_url = f"https://raw.githubusercontent.com/{own_repo}/main/icons/{slug}.png"
        bundle_id = cached.get("bundleIdentifier")
        print(f"[CACHED] {source_repo} ({latest['version']}) -> ikon resmi sudah tersimpan")
    else:
        ipa_icon, bundle_id = extract_from_ipa(latest["downloadURL"])
        if ipa_icon:
            icon_file.write_bytes(ipa_icon)
            icon_url = f"https://raw.githubusercontent.com/{own_repo}/main/icons/{slug}.png"
            print(f"[ICON-IPA] {source_repo} ({latest['version']}) -> ekstrak dari .ipa")
        else:
            repo_icon = extract_icon_from_repo(source_repo, default_branch, token)
            if repo_icon:
                icon_file.write_bytes(repo_icon)
                icon_url = f"https://raw.githubusercontent.com/{own_repo}/main/icons/{slug}.png"
                print(f"[ICON-REPO] {source_repo} ({latest['version']}) -> ambil dari AppIcon repo")
            else:
                icon_url = avatar_url
                print(f"[ICON-FALLBACK] {source_repo} ({latest['version']}) -> fallback avatar dev")

    if not bundle_id:
        bundle_id = f"com.github.{sanitize_id(owner)}.{sanitize_id(repo_name)}"

    raw_desc = repo_desc or latest["localizedDescription"] or f"{display_name} by {owner}"
    full_desc = append_footer(raw_desc)
    subtitle = repo_desc[:90] if repo_desc else f"By {owner}"

    return {
        "name": display_name,
        "bundleIdentifier": bundle_id,
        "developerName": owner,
        "subtitle": subtitle,
        "localizedDescription": full_desc,
        "iconURL": icon_url,
        "tintColor": "#007AFF",
        "version": latest["version"],
        "versionDate": latest["date"],
        "versionDescription": latest["localizedDescription"],
        "downloadURL": latest["downloadURL"],
        "size": latest["size"],
        "versions": versions,
    }


def fetch_external_json_source(
    url: str,
    token: str | None,
    desc_cache: dict[str, str],
    budget: list[int],
) -> list[dict]:
    """Tarik daftar aplikasi langsung dari JSON AltSource eksternal."""
    data = fetch_json(url)
    raw_apps = data.get("apps")
    if not isinstance(raw_apps, list):
        print(f"[SKIP-EXT] {url}: tidak ada array 'apps'")
        return []

    source_name = data.get("name") or urllib.parse.urlparse(url).netloc
    imported = []

    for item in raw_apps:
        if not isinstance(item, dict):
            continue

        name = (item.get("name") or "").strip()
        if not name:
            continue

        raw_versions = item.get("versions") if isinstance(item.get("versions"), list) else []
        versions = []
        for v in raw_versions[:MAX_RELEASES_PER_REPO]:
            if not isinstance(v, dict) or not v.get("downloadURL"):
                continue
            versions.append(
                {
                    "version": clean_version(str(v.get("version") or "1.0")),
                    "date": str(v.get("date") or ""),
                    "localizedDescription": str(v.get("localizedDescription") or ""),
                    "downloadURL": str(v["downloadURL"]),
                    "size": int(v.get("size") or 0),
                }
            )

        download_url = item.get("downloadURL") or (versions[0]["downloadURL"] if versions else "")
        if not download_url:
            continue

        version_str = clean_version(
            str(item.get("version") or (versions[0]["version"] if versions else "1.0"))
        )
        version_date = str(item.get("versionDate") or (versions[0]["date"] if versions else ""))
        version_desc = str(
            item.get("versionDescription")
            or (versions[0]["localizedDescription"] if versions else "")
        )
        size = int(item.get("size") or (versions[0]["size"] if versions else 0))

        if not versions:
            versions = [
                {
                    "version": version_str,
                    "date": version_date,
                    "localizedDescription": version_desc,
                    "downloadURL": str(download_url),
                    "size": size,
                }
            ]

        dev = (item.get("developerName") or source_name).strip()
        bundle_id = (
            item.get("bundleIdentifier")
            or f"com.external.{sanitize_id(dev)}.{sanitize_id(name)}"
        ).strip()
        raw_desc = resolve_original_description(item, token, desc_cache, budget)
        desc = append_footer(raw_desc)
        subtitle = (item.get("subtitle") or raw_desc[:90]).strip()
        icon_url = (item.get("iconURL") or "").strip()

        imported.append(
            {
                "name": name,
                "bundleIdentifier": bundle_id,
                "developerName": dev,
                "subtitle": subtitle,
                "localizedDescription": desc,
                "iconURL": icon_url,
                "tintColor": item.get("tintColor") or "#007AFF",
                "version": version_str,
                "versionDate": version_date,
                "versionDescription": version_desc,
                "downloadURL": str(download_url),
                "size": size,
                "versions": versions,
            }
        )

    print(f"[EXT-OK] {url} -> {len(imported)} app diambil")
    return imported


def main():
    token = os.environ.get("GITHUB_TOKEN")
    own_repo = os.environ.get("GITHUB_REPOSITORY", "ibaalwww/iBaal-CERT-STORE")
    ICONS_DIR.mkdir(parents=True, exist_ok=True)

    existing_cache = load_existing_cache()
    desc_cache = load_desc_cache()
    desc_budget = [MAX_DESC_LOOKUPS_PER_RUN]

    with open(SOURCES_FILE, "r", encoding="utf-8") as f:
        sources = json.load(f)

    apps = []
    seen_bundle_ids = set()

    for raw in sources:
        entry_str = raw.strip() if isinstance(raw, str) else ""
        if not entry_str:
            continue

        if entry_str.startswith(("http://", "https://")):
            try:
                ext_apps = fetch_external_json_source(entry_str, token, desc_cache, desc_budget)
                for app in ext_apps:
                    bid = app["bundleIdentifier"].lower()
                    if bid not in seen_bundle_ids:
                        seen_bundle_ids.add(bid)
                        apps.append(app)
            except Exception as e:
                print(f"[SKIP-EXT] {entry_str}: {e}")
            continue

        if "/" not in entry_str:
            continue
        try:
            entry = build_app_entry(entry_str, own_repo, token, existing_cache)
            if entry:
                bid = entry["bundleIdentifier"].lower()
                if bid not in seen_bundle_ids:
                    seen_bundle_ids.add(bid)
                    apps.append(entry)
        except urllib.error.HTTPError as e:
            print(f"[SKIP] {entry_str}: HTTP {e.code}")
        except Exception as e:
            print(f"[SKIP] {entry_str}: {e}")

    for app in apps:
        if isinstance(app, dict):
            app["localizedDescription"] = append_footer(app.get("localizedDescription"))

    save_desc_cache(desc_cache)

    owner_name = own_repo.split("/")[0]
    store_icon_url = f"https://github.com/{owner_name}.png"
    try:
        owner_info = gh_api(f"https://api.github.com/users/{owner_name}", token)
        avatar_api_url = owner_info.get("avatar_url") or store_icon_url
        avatar_bytes = download_bytes(avatar_api_url)
        ext = "jpg" if avatar_bytes.startswith(b"\xff\xd8") else "png"
        store_icon_file = ICONS_DIR / f"store-icon.{ext}"
        store_icon_file.write_bytes(avatar_bytes)
        store_icon_url = f"https://raw.githubusercontent.com/{own_repo}/main/icons/store-icon.{ext}"
        print(f"[STORE-ICON] Disimpan ke {store_icon_file}")
    except Exception as e:
        print(f"[WARN] Gagal simpan PP store: {e}")

    altsource = {
        "name": "iBaal CERT Store",
        "identifier": "com.ibaal.certstore.repo",
        "subtitle": "Auto-synced iOS IPA Hub",
        "description": (
            "iBaal CERT Store Hub — All-in-one auto-synced iOS IPA collection. "
            "Automatically fetches the latest builds every few hours so your Discover "
            "feed stays fresh without manual source hunting. Need an Apple Developer "
            "Certificate? Visit ibaal.my.id"
        ),
        "iconURL": store_icon_url,
        "sourceImageURL": store_icon_url,
        "imageURL": store_icon_url,
        "icon": store_icon_url,
        "iconUrl": store_icon_url,
        "headerURL": store_icon_url,
        "sourceIconURL": store_icon_url,
        "avatarURL": store_icon_url,
        "logoURL": store_icon_url,
        "META": {
            "repoName": "iBaal CERT Store",
            "repoIcon": store_icon_url,
        },
        "website": "https://ibaal.my.id",
        "tintColor": "#007AFF",
        "news": [
            {
                "title": "iBaal CERT Store Hub",
                "identifier": "ibaal-announcement-1",
                "caption": "Auto-synced iOS IPA Hub — Need an Apple Developer Certificate? Visit ibaal.my.id",
                "date": "2026-12-14",
                "tintColor": "#007AFF",
                "url": "https://ibaal.my.id",
                "notify": False,
            }
        ],
        "apps": apps,
    }

    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(altsource, f, indent=2, ensure_ascii=False)
        f.write("\n")

    print(f"Selesai! Total aplikasi masuk apps.json: {len(apps)}")


if __name__ == "__main__":
    main()
