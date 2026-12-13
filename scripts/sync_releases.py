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


def get_release_by_tag(own_repo: str, tag: str, token: str) -> dict | None:
    url = f"https://api.github.com/repos/{own_repo}/releases/tags/{tag}"
    try:
        return gh_api(url, token)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise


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
            if a.get("name", "").lower().endswith((".ipa", ".tipa"))
        ]
        if not ipa_assets:
            print(f"[SKIP] {source_repo}: tidak ada file .ipa/.tipa di latest release")
            continue

        raw_tag = release.get("tag_name") or "latest"
        repo_short = source_repo.split("/")[-1]
        # 1 tag per aplikasi agar versi baru menumpuk sebagai aset di release aplikasi yang sama
        app_tag = sanitize_tag(f"{repo_short}-latest")

        existing_rel = get_release_by_tag(own_repo, app_tag, token)
        existing_asset_names = set()
        if existing_rel:
            existing_asset_names = {a.get("name", "") for a in existing_rel.get("assets", [])}

        downloaded_paths = []
        for asset in ipa_assets:
            base_name = asset["name"]
            stem, ext = os.path.splitext(base_name)
            versioned_name = sanitize_tag(f"{stem}-{raw_tag}") + ext

            if versioned_name in existing_asset_names or base_name in existing_asset_names:
                continue

            dest = DOWNLOAD_DIR / versioned_name
            print(f"[DOWNLOAD] {source_repo} ({raw_tag}) -> {versioned_name}")
            download_file(asset["browser_download_url"], dest, token)
            downloaded_paths.append(str(dest))

        if not downloaded_paths:
            print(f"[UP-TO-DATE] {source_repo} ({raw_tag}) sudah tersimpan")
            continue

        title = f"{repo_short} ({raw_tag})"
        notes = (
            f"Latest upstream version: `{raw_tag}` dari `{source_repo}`\n\n"
            f"{(release.get('body') or '').strip()[:1500]}"
        )

        if not existing_rel:
            cmd = [
                "gh", "release", "create", app_tag,
                *downloaded_paths,
                "--title", title,
                "--notes", notes,
            ]
            subprocess.run(cmd, check=True)
            print(f"[CREATED] Release baru: {app_tag} ({raw_tag})")
        else:
            upload_cmd = [
                "gh", "release", "upload", app_tag,
                *downloaded_paths,
                "--clobber",
            ]
            subprocess.run(upload_cmd, check=True)

            edit_cmd = [
                "gh", "release", "edit", app_tag,
                "--title", title,
                "--notes", notes,
            ]
            subprocess.run(edit_cmd, check=True)
            print(f"[UPDATED] Release {app_tag} diperbarui ke {raw_tag}")

        for p in downloaded_paths:
            Path(p).unlink(missing_ok=True)


if __name__ == "__main__":
    main()
