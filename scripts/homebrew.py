# /// script
# requires-python = ">=3.13,<3.14"
# dependencies = ["packaging==25.0"]
# ///
"""Build first-party wheels and a macOS tap formula. No upload or installation."""
import argparse
from hashlib import sha256
from pathlib import Path
import re
import runpy
import subprocess
import tarfile
import tempfile
import tomllib
from urllib.parse import unquote

from packaging.markers import Marker
from packaging.tags import compatible_tags, cpython_tags, mac_platforms
from packaging.utils import parse_wheel_filename

ROOT = Path(__file__).resolve().parents[1]
VERSION = runpy.run_path(str(ROOT / "exchange_mail/__init__.py"))["__version__"]
PROJECT = "https://github.com/" + runpy.run_path(str(ROOT / "exchange_mail/github_release.py"))["build_repository"]()
REGISTRY = PROJECT + "/releases/download"


def dependencies(arch):
    platforms = list(mac_platforms((14, 0), arch))
    tags = [*cpython_tags((3, 13), platforms=platforms),
            *compatible_tags((3, 13), interpreter="cp313", platforms=platforms)]
    exported = subprocess.check_output(["uv", "export", "--locked", "--all-packages", "--no-emit-workspace",
                                        "--no-dev", "--format", "pylock.toml"], cwd=ROOT)
    for package in tomllib.loads(exported.decode())["packages"]:
        if "marker" in package and not Marker(package["marker"]).evaluate(
                {"platform_machine": arch, "sys_platform": "darwin"}):
            continue
        by_tag = {}
        for wheel in package["wheels"]:
            filename = unquote(wheel["url"].rsplit("/", 1)[1])
            for tag in parse_wheel_filename(filename)[-1]:
                by_tag[tag] = wheel
        wheel = next((by_tag[tag] for tag in tags if tag in by_tag), None)
        if not wheel:
            raise ValueError(f"No compatible {arch} wheel for {package['name']}")
        if not re.fullmatch(r"https://files\.pythonhosted\.org/packages/[a-zA-Z0-9/._%+-]+\.whl", wheel["url"]):
            raise ValueError("Unexpected wheel origin")
        yield package["name"], (wheel["url"], wheel["hashes"]["sha256"])


def formula(archive, local=False, revision=0):
    suffix = f"-brew.{revision}" if revision else ""
    source = archive.as_uri() if local else f"{REGISTRY}/v{VERSION}{suffix}/{archive.name}"
    revision_line = f"\n  revision {revision}" if revision else ""
    wheels = dict(dependencies("arm64"))
    lines = [f'''class ExchangeMail < Formula
  desc "Baton CLI and MCP server for Outlook, Gmail and Yahoo Mail"
  homepage "{PROJECT}"
  url "{source}"
  version "{VERSION}"
  sha256 "{sha256(archive.read_bytes()).hexdigest()}"
  license "MIT"{revision_line}

  depends_on "python@3.13"
  depends_on arch: :arm64
  depends_on macos: :sonoma
''']
    for name, (url, checksum) in sorted(wheels.items()):
        lines.extend([f'  resource "{name}" do', f'    url "{url}", using: :nounzip',
                      f'    sha256 "{checksum}"', "  end\n"])
    lines.append('''  def install
    system Formula["python@3.13"].opt_bin/"python3.13", "-m", "venv", libexec
    resources.each do |r|
      r.stage { buildpath.install Dir["*.whl"] }
    end
    system libexec/"bin/python", "-m", "pip", "install", "--no-index", "--no-deps", *Dir["*.whl"]
    system libexec/"bin/python", "-m", "pip", "check"
    bin.install_symlink libexec/"bin/baton", libexec/"bin/baton-mcp", libexec/"bin/exchange-mail"
    # Preserve existing 1.0 host registrations across upgrades.
    bin.install_symlink libexec/"bin/baton-mcp" => "#{name}-mcp"
    (libexec/"homebrew-install").write (opt_bin/"baton-mcp").to_s''')
    if local:
        # Only local builds check the original source tap, not the clone installed by brew.
        formula_uri = (archive.parent.parent / "local-tap/Formula/exchange-mail.rb").as_uri()
        lines.append(f'    (libexec/"local-update-source").write "{formula_uri}"')
    lines.append('''  end

  def caveats
    <<~EOS
      Quit the apps you want to connect, then run this in Terminal
        baton setup

      For Outlook, sign in to Microsoft and choose Claude Desktop, Claude Code
      or Codex, set permissions and optionally name your mailbox.
      For Gmail or Yahoo, see the account setup guide on the Baton homepage.

      Already signed in? Register more apps with baton setup --agents-only.
      Change access for a mailbox at any time with baton permissions.
      To choose background sync and history for a mailbox, run baton sync-settings.
      Choose on demand in sync-settings before uninstalling to remove login jobs.
      For manual configuration, run baton-mcp --print-config.
      Check for releases with baton check-update.
      Upgrading from before 0.6? Reconnect Outlook in each host once.
      The shared MCP service starts automatically. Check it with baton doctor.
      Running automatic sync jobs reload on upgrade. Check versions with baton doctor.
      Run baton service stop before uninstalling.
    EOS
  end

  test do
    assert_match version.to_s, shell_output("#{bin}/baton --version")
    assert_match version.to_s, shell_output("#{bin}/baton-mcp --version")
    assert_match "service", shell_output("#{bin}/baton service --help")
    assert_match "mailbox", shell_output("#{bin}/baton permissions --help")
    assert_match "mailbox", shell_output("#{bin}/baton sync-settings --help")
    system libexec/"bin/python", "-I", "-c", "import hx_live, sqlcipher3, exchange_mail.background"
    system libexec/"bin/python", "-I", "-c", "from exchange_mail import markdown_body; assert '<strong>Test</strong>' in markdown_body.render('**Test**')"
  end
end
''')
    return "\n".join(lines)


def local_tap(out, recipe):
    """Homebrew requires a Git tap. Only the generated formula goes in this private local repo."""
    tap = out.parent / "local-tap"
    directory = tap / "Formula"
    directory.mkdir(parents=True, exist_ok=True)
    def git(*args):
        subprocess.run(["git", "-C", str(tap), *args], check=True)
    if not (tap / ".git").is_dir():
        git("init", "-b", "codex/local")
    target = directory / "exchange-mail.rb"
    if not target.exists() or target.read_text() != recipe:
        target.write_text(recipe)
        git("add", "Formula/exchange-mail.rb")
        git("diff", "--cached", "--stat")
        git("diff", "--cached", "--check")
        git("-c", "user.name=Local build", "-c", "user.email=build@example.invalid",
            "-c", "commit.gpgsign=false", "commit", "-m", f"Local exchange-mail {VERSION}", "--",
            "Formula/exchange-mail.rb")
    print(f"brew tap d0lb33/local-mail {tap.as_uri()}")
    print("brew trust --formula d0lb33/local-mail/exchange-mail")
    print("brew install d0lb33/local-mail/exchange-mail")
    print("baton setup")


def main():
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", VERSION):
        raise SystemExit("The stable tap excludes prereleases. Use python -m scripts.build_desktop.")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--local", action="store_true", help="generate a local Git tap for this Mac")
    parser.add_argument("--revision", type=int, default=0, help="Homebrew revision for the same public version")
    args = parser.parse_args()
    if args.revision < 0 or (args.revision and args.local):
        parser.error("Use a positive revision for a public build only.")
    build = f"{VERSION}-brew.{args.revision}" if args.revision else VERSION
    out = ROOT / "dist" / "homebrew" / build
    out.mkdir(exist_ok=True, parents=True)
    archive = out / f"exchange-mail-{build}.tar.gz"
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(["uv", "build", "--wheel", "--all-packages", "--out-dir", tmp], cwd=ROOT, check=True)
        wheels = sorted(Path(tmp).glob("*.whl"))
        if [p.name for p in wheels] != [f"{name}-{VERSION}-py3-none-any.whl" for name in ("exchange_mail", "hx_live")]:
            raise ValueError("Expected one matching wheel per workspace package")
        with tarfile.open(archive, "w:gz") as tar:
            for wheel in wheels:
                tar.add(wheel, arcname=f"exchange-mail-{VERSION}/{wheel.name}")
    if args.local:
        local_tap(out, formula(archive, local=True))
    else:
        (out / "exchange-mail.rb").write_text(formula(archive, revision=args.revision))
    print(out)


if __name__ == "__main__":
    main()
