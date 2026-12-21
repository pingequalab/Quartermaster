"""The experimental profile needs its explicit hardware guards and separate packaging route."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from tools import check_scout_gpio_build as guard


@pytest.fixture
def compiled(tmp_path, monkeypatch):
    (tmp_path / "sdkconfig").write_text("\n".join(guard.REQUIRED))
    (tmp_path / "project_description.json").write_text(json.dumps({"target": "esp32c5", "project_version": "bench"}))
    symbols = {"main": " U hub_init\n U scan_init\n", "uplink":
               " U usb_serial_jtag_read_bytes\n U usb_serial_jtag_write_bytes\n"}
    monkeypatch.setattr(guard.subprocess, "check_output",
                        lambda args, **kw: symbols[Path(args[-1]).name.split(".")[0]])
    return tmp_path, symbols


def test_compiled_gpio_profile_is_disarmed(compiled):
    assert guard.check(compiled[0]) == "bench"


@pytest.mark.parametrize("object_name,symbol", [("main", "gpio_config"), ("main", "led_init"),
                                               ("uplink", "uart_driver_install"), ("uplink", "uart_write_bytes")])
def test_compiled_pin_setup_is_refused(compiled, object_name, symbol):
    build, symbols = compiled
    symbols[object_name] += " U " + symbol
    with pytest.raises(ValueError, match="GPIO/UART"):
        guard.check(build)


@pytest.mark.parametrize("flag", sorted(guard.REQUIRED))
def test_wrong_profile_or_console_setting_is_refused(compiled, flag):
    build, _ = compiled
    (build / "sdkconfig").write_text("\n".join(guard.REQUIRED - {flag}))
    with pytest.raises(ValueError, match="configuration"):
        guard.check(build)


def test_mixed_scout_profiles_refused(compiled):
    build, _ = compiled
    (build / "sdkconfig").write_text("\n".join(guard.REQUIRED | {"CONFIG_QM_SCOUT_USB=y"}))
    with pytest.raises(ValueError, match="configuration"):
        guard.check(build)


def enable_bench(compiled):
    build, symbols = compiled
    (build / "sdkconfig").write_text("\n".join(guard.REQUIRED | {"CONFIG_QM_SCOUT_GPIO_POLL_BENCH=y"}))
    symbols["uplink"] += "\n".join(" U scout_gpio_uart_" + name for name in ("init", "enqueue", "poll", "abort"))
    symbols["scout_gpio_uart"] = "\n".join(" U " + name for name in (
        "gpio_reset_pin", "gpio_set_direction", "gpio_set_pull_mode", "uart_driver_install",
        "uart_driver_delete", "uart_param_config", "uart_set_pin", "uart_read_bytes",
        "uart_write_bytes", "uart_wait_tx_done", "qm_sp_feed"))
    return build, symbols


def test_bench_guard_requires_explicit_selection_and_bounded_adapter(compiled):
    build, _ = enable_bench(compiled)
    with pytest.raises(ValueError, match="selection"):
        guard.check(build)
    assert guard.check(build, bench=True) == "bench"


@pytest.mark.parametrize("object_name,symbol", [("uplink", "scout_gpio_uart_abort"),
                                               ("scout_gpio_uart", "qm_sp_feed"),
                                               ("scout_gpio_uart", "uart_wait_tx_done")])
def test_bench_missing_transport_or_drain_refused(compiled, object_name, symbol):
    build, symbols = enable_bench(compiled)
    symbols[object_name] = symbols[object_name].replace(" U " + symbol, "")
    with pytest.raises(ValueError, match="hooks|hardware"):
        guard.check(build, bench=True)


def test_bench_additional_hardware_interface_refused(compiled):
    build, symbols = enable_bench(compiled)
    symbols["scout_gpio_uart"] += "\n U gpio_config"
    with pytest.raises(ValueError, match="hardware"):
        guard.check(build, bench=True)


def test_disarmed_does_not_link_bench_transport(compiled):
    build, symbols = compiled
    symbols["uplink"] += "\n U scout_gpio_uart_init"
    with pytest.raises(ValueError, match="hooks"):
        guard.check(build)


def test_flow_requires_exact_core_and_explicit_profile(compiled):
    build, symbols = enable_bench(compiled)
    with (build / "sdkconfig").open("a") as out:
        out.write("\nCONFIG_QM_SCOUT_GPIO_FLOW=y\n")
    symbols["uplink"] = symbols["uplink"].replace(" U scout_gpio_uart_enqueue", " U scout_gpio_uart_enqueue_epoch")
    symbols["uplink"] += "\n U scout_gpio_uart_epoch"
    symbols["scout_gpio_uart"] = symbols["scout_gpio_uart"].replace("qm_sp_feed", "qm_sp2_feed")
    assert guard.check(build, flow=True) == "bench"
    for kwargs in ({}, {"bench": True}, {"bench": True, "flow": True}):
        with pytest.raises(ValueError, match="selection"):
            guard.check(build, **kwargs)
    symbols["scout_gpio_uart"] += "\n U qm_sp_feed"
    with pytest.raises(ValueError, match="hardware"):
        guard.check(build, flow=True)


@pytest.mark.parametrize("scout", [False, True])
def test_release_packager_refuses_experimental_before_creating_output(tmp_path, scout):
    packager = Path(__file__).resolve().parents[1] / "firmware" / "quartermaster-node" / "package.py"
    build = tmp_path / "build-esp32c5"
    build.mkdir()
    (build / "sdkconfig").write_text("CONFIG_QM_SCOUT_GPIO=y\n")
    out = tmp_path / "out"
    args = ["--scout-build", str(build)] if scout else ["--builds", str(tmp_path), "--targets", "esp32c5"]
    result = subprocess.run([sys.executable, str(packager), *args, "--out", str(out)], capture_output=True, text=True)
    assert result.returncode and "cannot be packaged" in result.stderr
    assert not out.exists()


def test_gpio_ci_builds_and_packages_the_separate_profile_with_pinned_idf():
    root = Path(__file__).resolve().parents[1]
    workflow = (root / ".github/workflows/firmware.yml").read_text()
    job = workflow.split("  scout-gpio:\n", 1)[1].split("\n  scout:\n", 1)[0]
    assert "esp_idf_version: v5.5.5" in job
    assert "cmake==4.0.3" in job
    assert "sh build-scout-gpio-flow.sh" in job
    assert "ref: c526b1c631475dd7970174f6cd199f37b972b22f" in job
    assert "path: reference-source/firmware/quartermaster-node" in job
    assert "--scout-gpio-build reference-source/firmware/quartermaster-node/build-scout-gpio-flow-c5" in job
    assert 'python3 tools/check_scout_gpio_equivalence.py' in job
    assert '--candidate-dir build/scout-gpio-reference' in job
    assert '--candidate-elf reference-source/firmware/quartermaster-node/build-scout-gpio-flow-c5/quartermaster-node.elf' in job
    assert '--candidate-config reference-source/firmware/quartermaster-node/build-scout-gpio-flow-c5/sdkconfig' in job
    assert '--reference-dir' not in job and '--reference-elf' not in job
    assert 'continue-on-error' not in job
    assert '::warning::' not in job
    triggers = workflow.split('permissions:', 1)[0]
    for name in ('tools/check_scout_gpio_equivalence.py', 'tests/test_scout_gpio_equivalence.py',
                 'tests/test_scout_gpio_build.py', 'tests/test_scout_gpio_recipe.py'):
        assert triggers.count(name) == 2
    metadata = job.split('name: quartermaster-scout-gpio-reference-build-metadata\n', 1)[1].split('      - name:', 1)[0]
    assert 'retention-days: 3' in metadata and 'if-no-files-found: error' in metadata
    paths = metadata.split('path: |\n', 1)[1].split('          if-no-files-found:', 1)[0].splitlines()
    assert {line.strip() for line in paths} == {
        'reference-source/firmware/quartermaster-node/build-scout-gpio-flow-c5/' + name
        for name in ('quartermaster-node.elf', 'quartermaster-node.map', 'sdkconfig',
                     'CMakeCache.txt', 'compile_commands.json')}
    recipe = (root / "firmware/quartermaster-node/build-scout-gpio-flow.sh").read_text()
    assert 'check_scout_gpio_build.py --flow "$dir"' in recipe


@pytest.mark.parametrize("defines,expected,success", [
    ([], 0, True),
    (["CONFIG_IDF_TARGET_ESP32C5", "CONFIG_QM_SCOUT_USB"], 1, True),
    (["CONFIG_IDF_TARGET_ESP32C5", "CONFIG_QM_SCOUT_GPIO"], 1, True),
    (["CONFIG_IDF_TARGET_ESP32C5", "CONFIG_QM_SCOUT_GPIO", "CONFIG_QM_SCOUT_GPIO_POLL_BENCH"], 1, True),
    (["CONFIG_IDF_TARGET_ESP32C5", "CONFIG_QM_SCOUT_GPIO", "CONFIG_QM_SCOUT_GPIO_POLL_BENCH", "CONFIG_QM_SCOUT_GPIO_FLOW"], 1, True),
    (["CONFIG_IDF_TARGET_ESP32C5", "CONFIG_QM_SCOUT_GPIO", "CONFIG_QM_SCOUT_GPIO_FLOW"], 0, False),
    (["CONFIG_IDF_TARGET_ESP32C5", "CONFIG_QM_SCOUT_GPIO_POLL_BENCH"], 0, False),
    (["CONFIG_IDF_TARGET_ESP32C5", "CONFIG_QM_SCOUT_USB", "CONFIG_QM_SCOUT_GPIO"], 1, False),
    (["CONFIG_IDF_TARGET_ESP32C3", "CONFIG_QM_SCOUT_GPIO"], 1, False),
    (["CONFIG_IDF_TARGET_ESP32C6", "CONFIG_QM_SCOUT_GPIO"], 1, False),
    (["CONFIG_IDF_TARGET_ESP32S3", "CONFIG_QM_SCOUT_GPIO"], 1, False),
])
def test_preprocessor_profile_isolation(tmp_path, defines, expected, success):
    compiler = shutil.which(os.environ.get("CC", "cc")) or shutil.which("gcc") or shutil.which("clang")
    if compiler is None:
        pytest.skip("C preprocessor unavailable")
    (tmp_path / "sdkconfig.h").write_text("\n".join("#define " + name + " 1" for name in defines))
    headers = Path(__file__).resolve().parents[1] / "firmware" / "quartermaster-node" / "main"
    source = '#include "profile.h"\n#if NODE_SCOUT_BOARD != %d\n#error Wrong board guards\n#endif\n' % expected
    result = subprocess.run([compiler, "-E", "-x", "c", "-I", str(tmp_path), "-I", str(headers), "-"],
                            input=source, capture_output=True, text=True)
    assert (result.returncode == 0) is success, result.stderr
