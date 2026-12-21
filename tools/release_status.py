#!/usr/bin/env python3
"""Read-only verification of Quartermaster releases and distribution catalogs."""

import argparse
import base64
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+\Z")
REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\Z")
SHA = re.compile(r"[0-9a-f]{64}\Z")
COMMIT = re.compile(r"[0-9a-f]{40}\Z")
STOCK = "https://cardputer.cc/generated/registry.json"
M5_REGISTRY = "https://raw.githubusercontent.com/CardputerZero/CardputerZero.github.io/main/generated/registry.json"
GHOST = "https://therezor.github.io/CardPuterZeroOS/store/catalog"
API = "https://api.github.com/repos/"
HATS = ("1.44inch", "1.3inch")


class Pending(Exception):
    """A release or external update has not appeared yet."""


class IntegrityError(Exception):
    """Published evidence disagrees with the expected release."""


class SafeRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        require(urlsplit(newurl).scheme == "https", "Redirect is not HTTPS")
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected is not None and urlsplit(req.full_url).netloc != urlsplit(newurl).netloc:
            redirected.remove_header("Authorization")
        return redirected


def require(condition, message):
    if not condition:
        raise IntegrityError(message)


def unique_fields(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "Duplicate build receipt field: " + key)
        result[key] = value
    return result


class Client:
    def __init__(self, token=None, timeout=30):
        self.token = token
        self.timeout = timeout

    def open(self, url):
        require(urlsplit(url).scheme == "https", "Only HTTPS download URLs are accepted")
        headers = {"User-Agent": "Quartermaster-release-status", "Accept": "application/json"}
        # Never send a GitHub credential to a catalog or asset host.
        if self.token and urlsplit(url).netloc == "api.github.com":
            headers["Authorization"] = "Bearer " + self.token
        return build_opener(SafeRedirect()).open(Request(url, headers=headers), timeout=self.timeout)

    def text(self, url):
        with self.open(url) as response:
            data = response.read(10 * 1024 * 1024 + 1)
        require(len(data) <= 10 * 1024 * 1024, "Metadata response exceeds 10 MiB")
        return data.decode("utf-8")

    def json(self, url):
        return json.loads(self.text(url))

    def digest(self, url, size):
        require(isinstance(size, int) and 0 < size < 2**31, "Invalid asset size")
        digest = hashlib.sha256()
        count = 0
        with self.open(url) as response:
            while True:
                chunk = response.read(1024 * 1024)
                if not chunk:
                    break
                count += len(chunk)
                require(count <= size, "Download exceeds its advertised size")
                digest.update(chunk)
        require(count == size, "Download size does not match metadata")
        return digest.hexdigest()


def sums(text):
    result = {}
    for line in text.splitlines():
        if not line.strip():
            continue
        match = re.fullmatch(r"([0-9a-f]{64}) [ *]([^/\\\r\n]+)", line)
        require(match is not None, "Invalid checksum entry")
        digest, name = match.groups()
        require(name not in result, "Duplicate checksum entry: " + name)
        result[name] = digest
    return result


def app_entries(value):
    if isinstance(value, dict):
        if value.get("share_code") == "WARD":
            yield value
        else:
            for child in value.values():
                yield from app_entries(child)
    elif isinstance(value, list):
        for child in value:
            yield from app_entries(child)


class Audit:
    def __init__(self, repo, version, client, download_images=False):
        if not REPO.fullmatch(repo) or not VERSION.fullmatch(version):
            raise ValueError("Use owner/repository and a numeric major.minor.patch version")
        self.repo, self.version, self.client = repo, version, client
        self.download_images = download_images
        self.checks = []
        self.releases = {}
        self.packages = {}
        self.commit = None

    def api(self, path):
        return self.client.json(API + self.repo + "/" + path)

    def check(self, name, action, external=False, url=None):
        row = {"name": name, "external": external, "url": url}
        try:
            row.update(status="pass", detail=action())
        except Pending as exc:
            row.update(status="pending", detail=str(exc))
        except IntegrityError as exc:
            row.update(status="fail", detail=str(exc))
        except HTTPError as exc:
            row.update(status="pending" if exc.code == 404 else "unknown", detail="HTTP %s" % exc.code)
        except (URLError, TimeoutError, OSError, ValueError, KeyError, TypeError) as exc:
            row.update(status="unknown", detail=type(exc).__name__ + ": " + str(exc))
        self.checks.append(row)

    def release(self, target):
        tag = ("pi-v" if target == "pi" else "v") + self.version
        release = self.api("releases/tags/" + tag)
        require(release["tag_name"] == tag and not release["draft"], "Release tag or draft state is wrong")
        if target == "cardputer":
            require(not release["prerelease"], "CardputerZero release is marked prerelease")
        assets = {asset["name"]: asset for asset in release["assets"]}
        require(len(assets) == len(release["assets"]), "Release contains duplicate asset names")
        if any(name.endswith(".next") for name in assets):
            raise Pending("Image asset replacement is still in progress")
        self.releases[target] = (tag, assets)
        package = ("quartermaster-pi" if target == "pi" else "quartermaster") + "_" + self.version + "_all.deb"
        if package not in assets or "SHA256SUMS" not in assets:
            raise Pending("Package/checksums are not published yet")
        hashes = sums(self.asset_text(target, "SHA256SUMS"))
        expected = hashes.get(package)
        require(expected is not None, "Package is absent from SHA256SUMS")
        self.verify_asset(target, package, expected, download=True)
        if target == "cardputer":
            if "quartermaster.deb" not in assets:
                raise Pending("Stable download alias is missing")
            require(hashes.get("quartermaster.deb") == expected, "Stable alias checksum differs")
            self.verify_asset(target, "quartermaster.deb", expected, download=True)
        self.packages[target] = {"sha256": expected, "size": assets[package]["size"]}
        return "Published package downloaded and SHA-256 verified" + ("; DIY prerelease" if release["prerelease"] else "")

    def asset(self, target, name):
        if target not in self.releases:
            raise Pending("Release metadata is unavailable")
        tag, assets = self.releases[target]
        if name not in assets:
            raise Pending(name + " is not published yet")
        asset = assets[name]
        expected = "https://github.com/%s/releases/download/%s/%s" % (self.repo, tag, name)
        require(asset["browser_download_url"] == expected, "Unexpected asset URL: " + name)
        require(asset.get("state") == "uploaded", "Asset upload is incomplete: " + name)
        return asset

    def asset_text(self, target, name):
        return self.client.text(self.asset(target, name)["browser_download_url"])

    def verify_asset(self, target, name, expected, download=False):
        require(SHA.fullmatch(expected) is not None, "Invalid SHA-256: " + name)
        asset = self.asset(target, name)
        require(asset.get("digest") == "sha256:" + expected, "GitHub digest differs: " + name)
        require(isinstance(asset["size"], int) and 0 < asset["size"] < 2**31, "Invalid asset size: " + name)
        if download:
            actual = self.client.digest(asset["browser_download_url"], asset["size"])
            require(actual == expected, "Downloaded SHA-256 differs: " + name)

    def cardputer_build_receipt(self):
        """Qualify only an explicitly recorded dispatch of the immutable release source."""
        name = "quartermaster-build.json"
        if name not in self.releases.get("cardputer", (None, {}))[1]:
            return False
        asset = self.asset("cardputer", name)
        require(type(asset.get("size")) is int and 0 < asset["size"] <= 16384,
                "Invalid build receipt size")
        text = self.asset_text("cardputer", name)
        data = text.encode("utf-8")
        require(len(data) == asset["size"], "Build receipt size differs")
        self.verify_asset("cardputer", name, hashlib.sha256(data).hexdigest())
        try:
            record = json.loads(text, object_pairs_hook=unique_fields)
        except json.JSONDecodeError as exc:
            raise IntegrityError("Invalid build receipt JSON") from exc
        fields = {"schema", "repository", "version", "tag", "source_commit", "workflow_commit",
                  "workflow_run_id", "package_sha256"}
        require(isinstance(record, dict) and set(record) == fields, "Invalid build receipt fields")
        require(type(record["schema"]) is int and record["schema"] == 1, "Unsupported build receipt schema")
        require(record["repository"] == self.repo and record["version"] == self.version and
                record["tag"] == "v" + self.version, "Build receipt release differs")
        require(isinstance(record["source_commit"], str) and COMMIT.fullmatch(record["source_commit"]) and
                record["source_commit"] == self.commit, "Build receipt source differs")
        require(isinstance(record["workflow_commit"], str) and COMMIT.fullmatch(record["workflow_commit"]),
                "Invalid build receipt workflow commit")
        run_id = record["workflow_run_id"]
        require(type(run_id) is int and 0 < run_id < 2**63, "Invalid build receipt workflow run")
        digest = record["package_sha256"]
        require(isinstance(digest, str) and SHA.fullmatch(digest), "Invalid build receipt package SHA-256")
        package = self.packages.get("cardputer")
        if package is None:
            raise Pending("Both CardputerZero package downloads must verify before using the build receipt")
        require(package["sha256"] == digest, "Build receipt package differs")
        for filename in ("quartermaster_" + self.version + "_all.deb", "quartermaster.deb"):
            self.verify_asset("cardputer", filename, digest)
        run = self.api("actions/runs/" + str(run_id))
        require(isinstance(run, dict), "Invalid recorded workflow response")
        require(type(run.get("id")) is int and run["id"] == run_id and run.get("name") == "Release" and
                run.get("path") == ".github/workflows/release.yml" and run.get("event") == "workflow_dispatch" and
                run.get("head_sha") == record["workflow_commit"], "Build receipt workflow differs")
        if run.get("status") != "completed":
            raise Pending("Recorded CardputerZero Release workflow is not completed")
        require(run.get("conclusion") == "success", "Recorded CardputerZero Release workflow did not succeed")
        return run_id

    def source(self):
        commits = []
        for tag in ("v" + self.version, "pi-v" + self.version):
            obj = self.api("git/ref/tags/" + tag)["object"]
            for _ in range(4):
                if obj["type"] == "commit":
                    break
                require(obj["type"] == "tag", "Release ref is not a commit or annotated tag")
                obj = self.api("git/tags/" + obj["sha"])["object"]
            require(obj["type"] == "commit", "Tag nesting is too deep")
            commits.append(obj["sha"])
        require(commits[0] == commits[1], "CardputerZero and DIY tags point to different source commits")
        self.commit = commits[0]
        manifest = self.api("contents/app-builder.json?ref=" + self.commit)
        content = json.loads(base64.b64decode(manifest["content"], validate=False))
        require(content["version"] == self.version, "Tagged application version does not match")
        runs = self.api("actions/runs?head_sha=" + self.commit + "&per_page=100")["workflow_runs"]
        recorded_release = None
        for name in ("Tests", "Release", "Raspberry Pi prerelease", "Raspberry Pi images"):
            matching = [run for run in runs if run["name"] == name and run["head_sha"] == self.commit]
            latest = max(matching, key=lambda run: run["id"]) if matching else None
            if name == "Release" and (latest is None or latest["status"] != "completed" or
                                      latest["conclusion"] != "success"):
                recorded_release = self.cardputer_build_receipt()
                if recorded_release:
                    continue
            if not matching:
                raise Pending("No run found for " + name + " at the tagged commit")
            if latest["status"] != "completed":
                raise Pending(name + " is " + latest["status"])
            require(latest["conclusion"] == "success", name + " did not succeed")
        detail = "Both tags and successful build/test/image workflows match " + self.commit
        if recorded_release:
            detail = "Both tags, exact-source Tests/Pi workflows and CardputerZero package receipt verify " + self.commit
            detail += "; successful Release dispatch " + str(recorded_release)
        return detail

    def latest(self):
        release = self.api("releases/latest")
        require(release["tag_name"] == "v" + self.version, "Latest does not point to the requested CardputerZero release")
        return "Latest points to the CardputerZero package"

    def images(self):
        entries = json.loads(self.asset_text("pi", "quartermaster-imager.json"))["os_list"]
        require(len(entries) == 2, "Imager must contain exactly two Waveshare images")
        expected_names = {"quartermaster-pi-%s-waveshare-%s-lcd-hat.img.xz" % (self.version, hat) for hat in HATS}
        actual_names = {entry["url"].rsplit("/", 1)[-1] for entry in entries}
        require(actual_names == expected_names, "Imager contains the wrong image variants")
        for entry in entries:
            name = entry["url"].rsplit("/", 1)[-1]
            asset = self.asset("pi", name)
            require(entry["url"] == asset["browser_download_url"], "Imager download URL differs")
            require(entry["image_download_size"] == asset["size"], "Imager download size differs")
            require(SHA.fullmatch(entry["extract_sha256"]) is not None and entry["extract_size"] > asset["size"],
                    "Invalid extracted image metadata")
            sidecar = sums(self.asset_text("pi", name + ".sha256"))
            require(set(sidecar) == {name}, "Image checksum sidecar names a different file")
            require(sidecar[name] == entry["image_download_sha256"], "Imager checksum differs")
            self.verify_asset("pi", name, sidecar[name], download=self.download_images)
        manifest = json.loads(self.asset_text("pi", "quartermaster.rpi-imager-manifest"))
        require(len(manifest["os_list"]) == 1, "Unexpected Imager manifest entries")
        require(manifest["os_list"][0]["subitems_url"] == self.asset("pi", "quartermaster-imager.json")["browser_download_url"],
                "Imager manifest points to a different release")
        return ("Both images downloaded and hashed; " if self.download_images else "Metadata only; image bytes not downloaded; ") + \
            "sidecars, GitHub digests and Imager URLs/sizes/hashes agree"

    def stock(self, registry=STOCK, label="Stock store"):
        entries = list(app_entries(self.client.json(registry)))
        require(len(entries) == 1, "Expected one WARD catalog entry")
        app = entries[0]
        if app["version"] != self.version:
            raise Pending(label + " lists " + app["version"])
        expected = self.packages.get("cardputer")
        if not expected:
            raise Pending("CardputerZero release checksum is unavailable")
        download = app["download"]
        require(download["package"] == "quartermaster", "Stock package identity differs")
        require(download["sha256"] == expected["sha256"] and download["size"] == expected["size"], "Stock metadata differs from release")
        url = "https://github.com/CardputerZero/packages/releases/download/apt-pool/quartermaster_%s_all.deb" % self.version
        require(download["url"] == url, "Unexpected stock download URL")
        require(self.client.digest(url, expected["size"]) == expected["sha256"], "Stock download differs from release")
        return "WARD lists " + self.version + "; primary package downloaded and verified"

    def ghost(self):
        rows = [line.split("\t") for line in self.client.text(GHOST).splitlines() if line.startswith("app\tquartermaster\t")]
        require(len(rows) == 1 and len(rows[0]) >= 15, "Malformed Quartermaster catalog entry")
        row = rows[0]
        if row[2] != self.version:
            raise Pending("Gh0st catalog lists %s; requested %s. Confirm the current release before requesting a refresh" %
                          (row[2], self.version))
        expected = self.packages.get("cardputer")
        if not expected:
            raise Pending("CardputerZero release checksum is unavailable")
        require(row[3] == str(expected["size"]) and row[4] == expected["sha256"], "Gh0st catalog checksum/size differs")
        url = "https://github.com/CardputerZero/packages/releases/download/apt-pool/quartermaster_%s_all.deb" % self.version
        require(row[11] == url and row[13] == "WARD", "Gh0st package URL/share code differs")
        require(self.client.digest(url, expected["size"]) == expected["sha256"], "Gh0st primary download differs")
        return "Catalog lists %s and primary download verified; catalog signature and regional mirror not checked" % self.version

    def run(self):
        root = "https://github.com/" + self.repo
        self.check("CardputerZero package", lambda: self.release("cardputer"), url=root + "/releases/tag/v" + self.version)
        self.check("DIY package", lambda: self.release("pi"), url=root + "/releases/tag/pi-v" + self.version)
        self.check("Source and workflows", self.source, url=root + "/actions")
        self.check("Latest release", self.latest, url=root + "/releases/latest")
        self.check("Waveshare images and Imager", self.images, url=root + "/releases/tag/pi-v" + self.version)
        self.check("Stock store", self.stock, external=True, url=STOCK)
        self.check("Gh0st OS 0.6.0+ store", lambda: self.stock(M5_REGISTRY, "Gh0st OS 0.6.0+ store"),
                   external=True, url=M5_REGISTRY)
        self.check("Legacy Gh0st catalog", self.ghost, external=True, url=GHOST)
        return {"schema": 1, "repository": self.repo, "version": self.version,
                "checked_at": datetime.now(timezone.utc).isoformat(), "source_commit": self.commit,
                "image_bytes_downloaded": self.download_images, "checks": self.checks,
                "physical_hardware_tested": False}


def exit_code(report):
    if any(row["status"] == "fail" for row in report["checks"]):
        return 1
    if any(row["status"] != "pass" and not row["external"] for row in report["checks"]):
        return 2
    return 0


def markdown(report):
    def escape(value):
        return str(value).replace("|", "\\|").replace("\n", " ").replace("\r", " ").replace("<", "&lt;")
    lines = ["# Quartermaster %s distribution status" % report["version"], "",
             "Checked: " + report["checked_at"], "", "| Destination/check | Status | Evidence |", "| --- | --- | --- |"]
    for row in report["checks"]:
        label = "[%s](%s)" % (escape(row["name"]), row["url"]) if row.get("url") else escape(row["name"])
        lines.append("| %s | %s | %s |" % (label, row["status"].upper(), escape(row["detail"])))
    lines += ["", "A successful audit can still report pending external stores. Read each status above.",
              "This report does not publish anything, verify physical hardware, merge upstream PRs, or verify Gh0st catalog signatures.", ""]
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default="valleytechsolutions/Quartermaster")
    parser.add_argument("--version", required=True)
    parser.add_argument("--download-images", action="store_true", help="Stream and hash both complete images (about 1.2 GB)")
    parser.add_argument("--json", type=Path, dest="json_path")
    parser.add_argument("--markdown", type=Path)
    args = parser.parse_args(argv)
    if not VERSION.fullmatch(args.version) or not REPO.fullmatch(args.repo):
        parser.error("Use owner/repository and a numeric major.minor.patch version")
    client = Client(os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN"))
    report = Audit(args.repo, args.version, client, args.download_images).run()
    for path, content in ((args.json_path, json.dumps(report, indent=2) + "\n"), (args.markdown, markdown(report))):
        if path:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
    print(markdown(report))
    return exit_code(report)


if __name__ == "__main__":
    sys.exit(main())
