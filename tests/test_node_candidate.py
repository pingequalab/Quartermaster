"""Candidate firmware identity stays separate from the hardware-tested asset gate."""

from copy import deepcopy
import json
from pathlib import Path
import struct

import pytest
import yaml

from tools import check_node_candidate as candidate


ROOT = Path(__file__).resolve().parents[1]


def package(tmp_path, profile):
    version = candidate.VERSIONS[profile]
    chips = candidate.CHIPS if profile == "standard" else {"esp32c5"}
    document = {"version": version, "chips": {}}
    if profile != "standard":
        document.update(profile=profile, board="scout-c5", transport="native-usb")
    if profile == "scout-gpio":
        document.update(gpio_transport="scout-gpio-poll-v2", gpio_baudrate=38400)
    for chip in chips:
        payload = bytearray(288)
        payload[0:2] = bytes((0xE9, 1))
        struct.pack_into("<I", payload, 28, 256)
        struct.pack_into("<I", payload, 32, 0xABCD5432)
        payload[48:48 + len(version)] = version.encode("ascii")
        image = bytes(512) + payload
        name = "quartermaster-node-%s-%s.bin" % (version, chip)
        (tmp_path / name).write_bytes(image)
        document["chips"][chip] = {"merged": {"file": name, "offset": 0, "size": len(image),
                                             "sha256": candidate.digest(image)},
                                  "app": {"slice": "merged", "offset": 512, "size": len(payload),
                                          "sha256": candidate.digest(payload)}}
    save(tmp_path, document)
    return document


def save(directory, document):
    (directory / "quartermaster-node.json").write_text(json.dumps(document), encoding="utf-8")


@pytest.mark.parametrize("profile", candidate.VERSIONS)
def test_separate_candidate_packages_validate_without_modification(tmp_path, profile):
    document = package(tmp_path, profile)
    before = {path.name: path.read_bytes() for path in tmp_path.iterdir()}
    assert candidate.check(profile, tmp_path) == (candidate.VERSIONS[profile], tuple(sorted(document["chips"])))
    assert {path.name: path.read_bytes() for path in tmp_path.iterdir()} == before


@pytest.mark.parametrize("profile", candidate.VERSIONS)
@pytest.mark.parametrize("change", ("version", "targets", "profile", "filename", "merged-hash", "merged-size",
                                    "app-hash", "app-offset", "app-size", "descriptor", "embedded-version"))
def test_old_mixed_or_damaged_candidate_packages_are_rejected(tmp_path, profile, change):
    document = package(tmp_path, profile)
    chip = document["chips"]["esp32c5"]
    if change == "version":
        document["version"] = "1.3.2-scout-gpio-exp.3"
    elif change == "targets":
        document["chips"]["esp32"] = deepcopy(chip)
    elif change == "profile":
        document["profile"] = "scout" if profile != "scout" else "scout-gpio"
    elif change == "filename":
        chip["merged"]["file"] = "../outside.bin"
    elif change == "merged-hash":
        chip["merged"]["sha256"] = "0" * 64
    elif change == "merged-size":
        chip["merged"]["size"] = True
    elif change == "app-hash":
        chip["app"]["sha256"] = "0" * 64
    elif change == "app-offset":
        chip["app"]["offset"] = True
    elif change == "app-size":
        chip["app"]["size"] -= 1
    else:
        path = tmp_path / chip["merged"]["file"]
        image = bytearray(path.read_bytes())
        image[512 + (32 if change == "descriptor" else 48)] ^= 1
        path.write_bytes(image)
        chip["merged"]["sha256"] = candidate.digest(image)
        chip["app"]["sha256"] = candidate.digest(image[512:])
    save(tmp_path, document)
    with pytest.raises(ValueError):
        candidate.check(profile, tmp_path)


def test_candidate_check_refuses_bundled_asset_locations(tmp_path, monkeypatch):
    package(tmp_path, "scout-gpio")
    monkeypatch.setattr(candidate, "ASSETS", tmp_path)
    with pytest.raises(ValueError, match="outside bundled"):
        candidate.check("scout-gpio", tmp_path)
    child = tmp_path / "scout" / "gpio"
    child.mkdir(parents=True)
    package(child, "scout-gpio")
    with pytest.raises(ValueError, match="outside bundled"):
        candidate.check("scout-gpio", child)


def test_current_source_versions_are_candidates_and_bundled_versions_are_unchanged():
    directory = ROOT / "firmware/quartermaster-node"
    files = {"standard": "sdkconfig.defaults", "scout": "sdkconfig.defaults.scout",
             "scout-gpio": "sdkconfig.defaults.scout-gpio-flow"}
    old = {"standard": ("", "1.3.1"), "scout": ("scout", "1.3.1-scout.1"),
           "scout-gpio": ("scout/gpio", "1.3.2-scout-gpio-exp.3")}
    for profile, filename in files.items():
        assert 'CONFIG_APP_PROJECT_VER="%s"' % candidate.VERSIONS[profile] in (directory / filename).read_text()
        suffix, version = old[profile]
        assert json.loads((ROOT / "quartermaster/assets/node" / suffix / "quartermaster-node.json").read_text())["version"] == version
    assert 'set(PROJECT_VER "1.3.3-rc2")' in (directory / "CMakeLists.txt").read_text()


def test_ci_reference_gate_and_current_candidate_builds_are_separate_and_mandatory():
    workflow = yaml.safe_load((ROOT / ".github/workflows/firmware.yml").read_text())
    jobs = workflow["jobs"]
    reference = jobs["scout-gpio"]
    assert not reference.get("continue-on-error") and not reference.get("if")
    steps = reference["steps"]
    assert steps[0]["uses"].startswith("actions/checkout@") and "ref" not in steps[0].get("with", {})
    pinned = [step for step in steps if step.get("with", {}).get("ref")]
    assert len(pinned) == 1
    assert pinned[0]["with"]["ref"] == "c526b1c631475dd7970174f6cd199f37b972b22f"
    assert pinned[0]["with"]["path"] == "reference-source"
    commands = "\n".join(step.get("run", "") for step in steps)
    assert "python3 tools/check_scout_gpio_equivalence.py" in commands
    assert "--reference-dir" not in commands and "--reference-elf" not in commands
    assert "reference-source/firmware/quartermaster-node/build-scout-gpio-flow-c5" in commands
    assert "--out build/scout-gpio-reference" in commands
    reference_build = next(step["with"] for step in steps if step.get("uses", "").startswith("espressif/"))
    for job_id, profile, output in (("node", "standard", "node-candidate"),
                                    ("scout", "scout", "scout-node-candidate"),
                                    ("scout-gpio-candidate", "scout-gpio", "scout-gpio-candidate")):
        job = jobs[job_id]
        assert not job.get("continue-on-error") and not job.get("if")
        steps = job["steps"]
        assert "ref" not in steps[0].get("with", {})
        builds = [step["with"] for step in steps if step.get("uses", "").startswith("espressif/")]
        assert len(builds) == 1 and builds[0]["path"] == "firmware/quartermaster-node"
        assert builds[0]["esp_idf_version"] == ("v5.5.6" if profile == "standard" else "v5.5.5")
        assert builds[0]["target"] == "esp32c5"
        if profile == "scout-gpio":
            assert builds[0]["command"] == reference_build["command"]
        commands = "\n".join(step.get("run", "") + step.get("with", {}).get("command", "") for step in steps)
        assert "tools/check_node_candidate.py %s build/%s" % (profile, output) in commands
        assert "check_scout_gpio_equivalence.py" not in commands
        assert "quartermaster/assets/node" not in commands and "::warning::" not in commands
        assert ("--out build/" + output) in commands or ("build-scout.sh ../../build/" + output) in commands
        artifacts = [step["with"] for step in steps if step.get("uses", "").startswith("actions/upload-artifact@")]
        assert artifacts and all("candidate" in item["name"] and item["if-no-files-found"] == "error" for item in artifacts)
    for job in jobs.values():
        for step in job["steps"]:
            assert not step.get("continue-on-error")
            if step.get("uses", "").startswith("actions/checkout@"):
                assert step["uses"] == "actions/checkout@d23441a48e516b6c34aea4fa41551a30e30af803"
