import json
import os
import re
import subprocess
import urllib.error
import urllib.request
from pathlib import Path

SOURCES_FILE = "sources.json"
DOWNLOAD_DIR = Path("tmp_ipas")


def gh_api(url: str, token: str):
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "User-Agent": "ipa-release-syncer",
        },
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def get_existing_tags(own_repo: str, token: str) -> set[str]:
    tags = set()
    page = 1
    while True:
        url = f"https://api.github.com/repos/{own_repo}/releases?per_page=100&page={page}"
        releases = gh_api(url, token)
        if not releases:
            break
        for r in releases:
            if r.get("tag_name"):
                tags.add(r["tag_name"])
        page += 1
    return tags


def sanitize_tag(text: str) -> str:
    return re.sub(r"[^a-zA-Z0-9._-]+", "-", text).strip("-")


def download_file(url: str, dest: Path, token: str):
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {token}",
            "User-Agent": "ipa-release-syncer",
        },
    )
    with urllib.request.urlopen(req, timeout=120) as resp, open(dest, "wb") as f:
        while True:
            chunk = resp.read(1024 * 256)
            if not chunk:
                break
            f.write(chunk)


def main():
    token = os.environ["GITHUB_TOKEN"]
    own_repo = os.environ["GITHUB_REPOSITORY"]

    with open(SOURCES_FILE, "r", encoding="utf-8") as f:
        sources = json.load(f)

    existing_tags = get_existing_tags(own_repo, token)
    DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)

    for source_repo in sources:
        source_repo = source_repo.strip()
        if not source_repo or "/" not in source_repo:
            continue

        try:
            release = gh_api(f"https://api.github.com/repos/{source_repo}/releases/latest", token)
        except urllib.error.HTTPError as e:
            print(f"[SKIP] {source_repo}: HTTP {e.code}")
            continue
        except Exception as e:
            print(f"[SKIP] {source_repo}: {e}")
            continue

        ipa_assets = [
            a for a in release.get("assets", [])
            if a.get("name", "").lower().endswith(".ipa")
        ]
        if not ipa_assets:
            print(f"[SKIP] {source_repo}: tidak ada file .ipa di latest release")
            continue

        raw_tag = release.get("tag_name") or "latest"
        repo_short = source_repo.split("/")[-1]
        target_tag = sanitize_tag(f"{repo_short}-{raw_tag}")

        if target_tag in existing_tags:
            print(f"[UP-TO-DATE] {source_repo} ({target_tag}) sudah ada")
            continue

        downloaded_paths = []
        for asset in ipa_assets:
            dest = DOWNLOAD_DIR / asset["name"]
            print(f"[DOWNLOAD] {source_repo} -> {asset['name']}")
            download_file(asset["browser_download_url"], dest, token)
            downloaded_paths.append(str(dest))

        title = f"{repo_short} {raw_tag}"
        notes = (
            f"Auto-synced dari `{source_repo}` ({raw_tag})\n\n"
            f"{(release.get('body') or '').strip()[:1500]}"
        )

        cmd = [
            "gh", "release", "create", target_tag,
            *downloaded_paths,
            "--title", title,
            "--notes", notes,
        ]
        subprocess.run(cmd, check=True)
        print(f"[PUBLISHED] Release baru: {target_tag}")

        for p in downloaded_paths:
            Path(p).unlink(missing_ok=True)


if __name__ == "__main__":
    main()
