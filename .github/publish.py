"""Publish from a clean hosted runner. No replacement of existing versioned assets."""
import base64
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import urllib.request

REPO = "d0lb33/exchange-mail-mcp"
TAP = "d0lb33/homebrew-mail"


def run(*args, **kwargs):
    subprocess.run(args, check=True, **kwargs)


def digest(file):
    return sha256(file.read_bytes()).hexdigest()


def download(url):
    with urllib.request.urlopen(url, timeout=60) as response:
        return response.read(160 * 1024 * 1024)


def api(path):
    return json.loads(subprocess.check_output(["gh", "api", "repos/" + REPO + "/" + path]))


def main():
    tag = os.environ["TAG"]
    version = tag[1:]
    beta = "b" in version
    token = os.environ.pop("TAP_TOKEN", "")
    if not token:
        raise SystemExit("Missing TAP_TOKEN")
    branch = "desktop-beta-1.0" if beta else "main"
    if subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip() != os.environ["REVISION"]:
        raise SystemExit("Checkout differs from reviewed revision")

    def check_refs():
        for ref in (tag, branch):
            if api("commits/" + ref)["sha"] != os.environ["REVISION"]:
                raise SystemExit("Tag or release branch moved. Review again.")

    check_refs()
    old_feed = None
    with tempfile.TemporaryDirectory() as tmp:
        tap = Path(tmp) / "tap"
        run("git", "clone", "--depth", "1", f"https://github.com/{TAP}.git", tap)
        if beta:
            out = Path("dist/beta")
            archive = out / f"ExchangeMail-{version}-arm64.zip"
            files = [archive, archive.with_suffix(".dmg")]
            manifest = out / "manifest.json"
            payload = json.loads(manifest.read_bytes())["payload"]
            if payload["sha256"] != digest(archive) or payload["version"] != version:
                raise SystemExit("Manifest mismatch")
            old_feed = feed_digest()
            target = tap / "Casks/exchange-mail-beta.rb"
            recipe = target.read_text()
            previous = re.search(r'  version "1\.0\.0,(\d+)"', recipe)[1]
            build = version.split("b")[1]
            if int(build) <= int(previous):
                raise SystemExit("Refusing beta downgrade")
            recipe = recipe.replace(f'  version "1.0.0,{previous}"', f'  version "1.0.0,{build}"')
            recipe, n = re.subn(r'  sha256 "[a-f0-9]{64}"', f'  sha256 "{digest(archive)}"', recipe)
            if n != 1:
                raise SystemExit("Unexpected cask")
            target.write_text(recipe)
        else:
            run("uv", "run", "--python", "3.13.12", "scripts/homebrew.py")
            out = Path("dist/homebrew") / version
            files = [out / f"exchange-mail-{version}.tar.gz"]
            target = tap / "Formula/exchange-mail.rb"
            old = re.search(r'  version "([0-9.]+)"', target.read_text())[1]
            if tuple(map(int, old.split("."))) >= tuple(map(int, version.split("."))):
                raise SystemExit("Refusing stable downgrade")
            target.write_bytes((out / "exchange-mail.rb").read_bytes())
        if digest(files[0]) not in target.read_text():
            raise SystemExit("Tap checksum mismatch")
        run("ruby", "-c", target)
        run("git", "add", target, cwd=tap)
        run("git", "diff", "--cached", "--stat", cwd=tap)
        run("git", "diff", "--cached", "--check", cwd=tap)
        run("git", "-c", "user.name=Exchange Mail Releases", "-c", "user.email=release@users.noreply.github.com",
            "commit", "-m", "Publish Exchange Mail " + version, cwd=tap)
        auth = base64.b64encode(("x-access-token:" + token).encode()).decode()
        env = {**os.environ, "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader",
               "GIT_CONFIG_VALUE_0": "Authorization: Basic " + auth}
        run("git", "push", "--dry-run", "origin", "HEAD:main", cwd=tap, env=env)
        notes = Path("CHANGELOG.md").read_text().split("\n## ", 2)[1].partition("\n")[2].strip()
        notes += "\n\n### SHA-256\n\n" + "\n".join(f"- `{digest(f)}` {f.name}" for f in files)
        options = ["--prerelease", "--latest=false"] if beta else ["--latest"]
        check_refs()
        run("gh", "release", "create", tag, "--repo", REPO, "--verify-tag", "--title", "Exchange Mail " + version,
            "--notes", notes, *options, *files)
        for file in files:
            raw = download(f"https://github.com/{REPO}/releases/download/{tag}/{file.name}")
            if sha256(raw).hexdigest() != digest(file):
                raise SystemExit("Public download mismatch")
        run("git", "push", "origin", "HEAD:main", cwd=tap, env=env)
        if beta:
            if old_feed != feed_digest():
                raise SystemExit("Feed changed during deployment")
            run("gh", "release", "upload", "desktop-beta", manifest, "--repo", REPO, "--clobber")
            if feed_digest() != "sha256:" + digest(manifest):
                raise SystemExit("Published feed mismatch")
            run("gh", "release", "edit", "desktop-beta", "--repo", REPO, "--prerelease", "--latest=false",
                "--notes", f"[Exchange Mail {version}](https://github.com/{REPO}/releases/tag/{tag})")


def feed_digest():
    release = api("releases/tags/desktop-beta")
    item = next(asset for asset in release["assets"] if asset["name"] == "manifest.json")
    if not release["prerelease"] or not item.get("digest"):
        raise SystemExit("Unexpected beta channel")
    return item["digest"]


if __name__ == "__main__":
    main()
