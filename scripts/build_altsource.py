import json
import os
import re
import urllib.error
import urllib.request

SOURCES_FILE = "sources.json"
OUTPUT_FILE = "apps.json"
MAX_RELEASES_PER_REPO = 10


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


def sanitize_id(text: str) -> str:
    return re.sub(r"[^a-zA-Z0-9]+", "", text).lower() or "app"


def clean_version(tag: str) -> str:
    v = (tag or "").strip().lstrip("vV")
    return v or "1.0"


def build_app_entry(source_repo: str, token: str | None) -> dict | None:
    owner, repo_name = source_repo.split("/", 1)

    repo_info = gh_api(f"https://api.github.com/repos/{source_repo}", token)
    repo_desc = (repo_info.get("description") or "").strip()
    avatar_url = (
        repo_info.get("owner", {}).get("avatar_url")
        or f"https://github.com/{owner}.png"
    )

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
    full_desc = repo_desc or latest["localizedDescription"] or f"{repo_name} by {owner}"
    subtitle = repo_desc[:90] if repo_desc else f"By {owner}"

    print(f"[OK] {source_repo} -> {len(versions)} versi (latest: {latest['version']})")

    return {
        "name": repo_name,
        "bundleIdentifier": f"com.github.{sanitize_id(owner)}.{sanitize_id(repo_name)}",
        "developerName": owner,
        "subtitle": subtitle,
        "localizedDescription": full_desc,
        "iconURL": avatar_url,
        "tintColor": "#007AFF",
        "version": latest["version"],
        "versionDate": latest["date"],
        "versionDescription": latest["localizedDescription"],
        "downloadURL": latest["downloadURL"],
        "size": latest["size"],
        "versions": versions,
    }


def main():
    token = os.environ.get("GITHUB_TOKEN")

    with open(SOURCES_FILE, "r", encoding="utf-8") as f:
        sources = json.load(f)

    apps = []
    for raw in sources:
        source_repo = raw.strip() if isinstance(raw, str) else ""
        if not source_repo or "/" not in source_repo:
            continue
        try:
            entry = build_app_entry(source_repo, token)
            if entry:
                apps.append(entry)
        except urllib.error.HTTPError as e:
            print(f"[SKIP] {source_repo}: HTTP {e.code}")
        except Exception as e:
            print(f"[SKIP] {source_repo}: {e}")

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
        "iconURL": "https://github.com/ibaalwww.png",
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
