"""Publish from a clean hosted runner. No replacement of existing versioned assets."""
import base64
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import runpy
import subprocess
import tempfile
import urllib.request

REPO = runpy.run_path(str(Path(__file__).resolve().parents[1] / "exchange_mail/github_release.py"))["build_repository"]()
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


ORDER = runpy.run_path(str(Path(__file__).resolve().parents[1] / "exchange_mail/versions.py"))["order"]
PREVIEW = "desktop-preview"


def prepare_tap(tap, version, archive, cli):
    formula = tap / "Formula/exchange-mail.rb"
    previous = re.search(r'^  version "([0-9.]+)"', formula.read_text(), re.M)[1]
    if ORDER(version) <= ORDER(previous):
        raise SystemExit("Refusing CLI downgrade")
    formula.write_bytes(cli.with_name("exchange-mail.rb").read_bytes())
    if (digest(cli) not in formula.read_text() or f'  version "{version}"' not in formula.read_text()
            or f"https://github.com/{REPO}/releases/download/v{version}/{cli.name}" not in formula.read_text()):
        raise SystemExit("Unexpected formula")
    cask = tap / "Casks/exchange-mail-app.rb"
    if cask.exists():
        current = re.search(r'^  version "([0-9.]+)"', cask.read_text(), re.M)[1]
        if ORDER(version) <= ORDER(current):
            raise SystemExit("Refusing cask downgrade")
    template = Path(".github/cask.rb.in").read_text().replace("@REPO@", REPO)
    cask.write_text(template.replace("@VERSION@", version).replace("@SHA256@", digest(archive)))
    (tap / "README.md").write_text(Path(".github/tap.md").read_text().replace("@REPO@", REPO))
    for file in (formula, cask):
        run("ruby", "-c", file)
    run("git", "add", formula, cask, "README.md", cwd=tap)
    run("git", "diff", "--cached", "--stat", cwd=tap)
    run("git", "diff", "--cached", "--check", cwd=tap)
    run("git", "-c", "user.name=Exchange Mail Releases", "-c", "user.email=release@users.noreply.github.com",
        "commit", "-m", "Publish Exchange Mail " + version, cwd=tap)


def preview_digest():
    tags = subprocess.check_output(["git", "ls-remote", "https://github.com/" + REPO + ".git",
                                    "refs/tags/" + PREVIEW])
    if not tags:
        return None
    release = api("releases/tags/" + PREVIEW)
    item = next(asset for asset in release["assets"] if asset["name"] == "manifest.json")
    if not release["prerelease"] or not item.get("digest"):
        raise SystemExit("Unexpected preview channel")
    return item["digest"]


def main():
    tag, revision = os.environ["TAG"], os.environ["REVISION"]
    version = tag.removeprefix("v")
    beta = not ORDER(version)[3]
    token = os.environ.pop("TAP_TOKEN", "")
    if subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip() != revision:
        raise SystemExit("Checkout differs from reviewed revision")

    def check_refs():
        for ref in (tag, "main"):
            if api("commits/" + ref)["sha"] != revision:
                raise SystemExit("Tag or main moved. Review again.")
        if ORDER(api("releases/latest")["tag_name"].removeprefix("v")) >= ORDER(version):
            raise SystemExit("Refusing to publish an older release")

    check_refs()
    out = Path("dist/desktop")
    archive = out / f"ExchangeMail-{version}-arm64.zip"
    manifest = out / "manifest.json"
    files = [archive, archive.with_suffix(".dmg"), manifest]
    payload = json.loads(manifest.read_bytes())["payload"]
    if payload["version"] != version or payload["sha256"] != digest(archive):
        raise SystemExit("Unexpected update payload")
    with tempfile.TemporaryDirectory() as tmp:
        if beta:
            old_feed = preview_digest()
            if old_feed:
                previous = download(f"https://github.com/{REPO}/releases/download/{PREVIEW}/manifest.json")
                if ("sha256:" + sha256(previous).hexdigest() != old_feed or
                        ORDER(json.loads(previous)["payload"]["version"]) >= ORDER(version)):
                    raise SystemExit("Preview changed or would go backwards")
        else:
            if not token:
                raise SystemExit("Missing TAP_TOKEN")
            cli = Path("dist/homebrew") / version / f"exchange-mail-{version}.tar.gz"
            files.append(cli)
            tap = Path(tmp) / "tap"
            run("git", "clone", "--depth", "1", f"https://github.com/{TAP}.git", tap)
            prepare_tap(tap, version, archive, cli)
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
        if beta:
            if old_feed != preview_digest():
                raise SystemExit("Preview changed during deployment")
            if old_feed:
                run("gh", "release", "upload", PREVIEW, manifest, "--repo", REPO, "--clobber")
            else:
                run("gh", "release", "create", PREVIEW, manifest, "--repo", REPO, "--target", revision,
                    "--title", "Exchange Mail beta update feed", "--prerelease", "--latest=false",
                    "--notes", "Signed update information for users who opt into Beta.")
            if preview_digest() != "sha256:" + digest(manifest):
                raise SystemExit("Published preview mismatch")
        else:
            if api("releases/latest")["tag_name"] != tag:
                raise SystemExit("Unexpected Latest release")
            run("git", "push", "origin", "HEAD:main", cwd=tap, env=env)


if __name__ == "__main__":
    main()
