"""Verify the single-source native SYNC-2W v4 C worker compiler, verifier CLI, and CI job."""

import json
from pathlib import Path
import shutil
import subprocess

import pytest
import yaml

from quartermaster.nodes import scout_companion_transport as transport_mod
from tools import check_scout_companion_worker as checker
from tools import scout_companion_setup as companion_setup


ROOT = Path(__file__).resolve().parents[1]
VENDOR = ROOT / "quartermaster" / "vendor" / "pingequa_sync2w"


def _copy_vendor(dst):
    shutil.copytree(VENDOR, dst)
    return dst


@pytest.mark.skipif(not shutil.which("cc"), reason="C compiler is needed for native worker checks")
def test_check_worker_end_to_end_and_cli_json(capsys):
    report = checker.check(compiler="cc", require_nm=bool(shutil.which("nm")))
    assert transport_mod.NATIVE_WORKER_SELF_TEST_BANNER in report["self_test"]
    assert len(report["binary_sha256"]) == 64
    assert list(transport_mod.NATIVE_WORKER_CFLAGS) == report["cflags"]
    assert report["cli_rejected"] == [list(args) for args in checker.REJECTED_CLI_INVOCATIONS]
    if shutil.which("nm"):
        assert report["symbols"]["checked"] is True
        assert report["symbols"]["undefined_symbol_count"] > 0

    rc = checker.main(["--compiler", "cc", "--json"])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["binary_sha256"] == report["binary_sha256"]
    assert payload["sources"]["origin_hashes"] == report["sources"]["origin_hashes"]


def test_compile_native_worker_rejects_missing_compiler_and_bad_extra_cflags():
    with pytest.raises(ValueError, match="unavailable"):
        transport_mod.compile_native_worker(compiler="definitely-not-a-real-cc-binary")
    valid_cc = "cc" if shutil.which("cc") else "/bin/sh"
    with pytest.raises(ValueError, match="non-empty strings"):
        transport_mod.compile_native_worker(compiler=valid_cc, extra_cflags=("",))
    with pytest.raises(ValueError, match="sequence"):
        transport_mod.compile_native_worker(compiler=valid_cc, extra_cflags="-O3")


def test_compile_native_worker_resolves_relative_output_path_and_cleans_on_failure(tmp_path, monkeypatch):
    vendor = _copy_vendor(tmp_path / "vendor")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(transport_mod.shutil, "which", lambda _name: "/usr/bin/fake-cc")

    seen_cmds = []

    def fake_run(cmd, **_kwargs):
        seen_cmds.append(cmd)
        if cmd[0] == "/usr/bin/fake-cc":
            Path(cmd[-1]).write_bytes(b"fake-bin")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="qm_sync2w_worker: SELF-TEST PASS\n", stderr="")

    monkeypatch.setattr(transport_mod.subprocess, "run", fake_run)
    built = transport_mod.compile_native_worker(output_path="sync2w-worker", compiler="cc", vendor_dir=vendor)
    expected = (tmp_path / "sync2w-worker").resolve()
    assert seen_cmds[1][0] == str(expected) and expected.is_file() and built["binary_bytes"] == b"fake-bin"

    def fail_toctou(cmd, **_kwargs):
        if cmd[0] == "/usr/bin/fake-cc":
            Path(cmd[-1]).write_bytes(b"stale-bin")
            worker_src = vendor / "qm_sync2w_worker.c"
            worker_src.write_bytes(worker_src.read_bytes() + b"\n/* changed */\n")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="qm_sync2w_worker: SELF-TEST PASS\n", stderr="")

    monkeypatch.setattr(transport_mod.subprocess, "run", fail_toctou)
    toctou_target = tmp_path / "dirty-worker"
    with pytest.raises(ValueError, match="changed during compilation"):
        transport_mod.compile_native_worker(output_path=toctou_target, compiler="cc", vendor_dir=vendor)
    assert not toctou_target.exists()


def test_setup_build_worker_wraps_compile_errors_as_setup_error(tmp_path, monkeypatch):
    monkeypatch.setattr(companion_setup.setup, "check_idle", lambda _paths: None)
    monkeypatch.setattr(transport_mod, "compile_native_worker",
                        lambda **_kwargs: (_ for _ in ()).throw(ValueError("forced compile error")))
    with pytest.raises(companion_setup.setup.SetupError, match="forced compile error"):
        companion_setup.build_worker(companion_setup.setup.Paths(tmp_path))


def test_compile_native_worker_surfaces_compile_and_self_test_failures(tmp_path, monkeypatch):
    vendor = _copy_vendor(tmp_path / "vendor")
    monkeypatch.setattr(transport_mod.shutil, "which", lambda _name: "/usr/bin/fake-cc")

    def fail_compile(cmd, **_kwargs):
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="error: -Werror triggered")

    monkeypatch.setattr(transport_mod.subprocess, "run", fail_compile)
    with pytest.raises(ValueError, match="-Werror triggered"):
        transport_mod.compile_native_worker(compiler="cc", vendor_dir=vendor)

    calls = []

    def fail_self_test(cmd, **_kwargs):
        calls.append(cmd)
        if len(calls) == 1:
            Path(cmd[-1]).write_bytes(b"fake-elf")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="missing pass banner\n", stderr="")

    monkeypatch.setattr(transport_mod.subprocess, "run", fail_self_test)
    with pytest.raises(ValueError, match="self-test failed"):
        transport_mod.compile_native_worker(compiler="cc", vendor_dir=vendor)


def test_compile_native_worker_detects_toctou_source_modification(tmp_path, monkeypatch):
    vendor = _copy_vendor(tmp_path / "vendor")
    monkeypatch.setattr(transport_mod.shutil, "which", lambda _name: "/usr/bin/fake-cc")

    def mutate_during_compile(cmd, **_kwargs):
        if cmd[0] == "/usr/bin/fake-cc":
            Path(cmd[-1]).write_bytes(b"fake-elf")
            worker_src = vendor / "qm_sync2w_worker.c"
            worker_src.write_bytes(worker_src.read_bytes() + b"\n/* mutated */\n")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="qm_sync2w_worker: SELF-TEST PASS\n", stderr="")

    monkeypatch.setattr(transport_mod.subprocess, "run", mutate_during_compile)
    with pytest.raises(ValueError, match="changed during compilation"):
        transport_mod.compile_native_worker(compiler="cc", vendor_dir=vendor)


def test_check_sources_rejects_crlf_hash_mismatch_and_missing_origin_entries(tmp_path):
    vendor = _copy_vendor(tmp_path / "vendor")
    assert set(checker.check_sources(vendor)["origin_hashes"]) >= checker.REQUIRED_ORIGIN_FILES

    crlf_vendor = _copy_vendor(tmp_path / "crlf")
    worker = crlf_vendor / "qm_sync2w_worker.c"
    worker.write_bytes(worker.read_bytes().replace(b"\n", b"\r\n", 1))
    with pytest.raises(ValueError, match="CRLF"):
        checker.check_sources(crlf_vendor)

    mismatch_vendor = _copy_vendor(tmp_path / "mismatch")
    engine = mismatch_vendor / "sync2w_fast.c"
    engine.write_bytes(engine.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        checker.check_sources(mismatch_vendor)

    missing_vendor = _copy_vendor(tmp_path / "missing-origin")
    (missing_vendor / "ORIGIN.md").write_text("# empty\n", encoding="utf-8")
    with pytest.raises(ValueError, match="missing canonical hashes"):
        checker.check_sources(missing_vendor)


def test_check_symbols_normalizes_elf_and_macho_and_blocks_forbidden(tmp_path, monkeypatch):
    binary = tmp_path / "sync2w-worker"
    binary.write_bytes(b"stub")

    monkeypatch.setattr(checker.shutil, "which", lambda _name: None)
    assert checker.check_symbols(binary, require_nm=False)["checked"] is False
    with pytest.raises(ValueError, match="unavailable"):
        checker.check_symbols(binary, require_nm=True)

    monkeypatch.setattr(checker.shutil, "which", lambda _name: "/usr/bin/nm")
    monkeypatch.setattr(
        checker.subprocess,
        "run",
        lambda cmd, **_kw: subprocess.CompletedProcess(
            cmd, 0, stdout="                 U clock_gettime@GLIBC_2.17\n                 U _printf\n", stderr=""
        ),
    )
    ok = checker.check_symbols(binary, require_nm=True)
    assert ok["checked"] is True and ok["undefined_symbol_count"] == 2

    for sample, expected in (
        ("                 U openpty@GLIBC_2.2.5\n", "openpty"),
        ("                 U _system\n", "system"),
        ("_popen$UNIX2003\n", "popen"),
        ("                 U __ptsname_r_chk@GLIBC_2.4\n", "ptsname_r"),
        ("___ptsname_r_chk\n", "ptsname_r"),
    ):
        monkeypatch.setattr(
            checker.subprocess,
            "run",
            lambda cmd, out=sample, **_kw: subprocess.CompletedProcess(cmd, 0, stdout=out, stderr=""),
        )
        with pytest.raises(ValueError, match=expected):
            checker.check_symbols(binary, require_nm=True)

    # Non-zero nm exit must fail explicitly.
    monkeypatch.setattr(
        checker.subprocess,
        "run",
        lambda cmd, **_kw: subprocess.CompletedProcess(cmd, 1, stdout="", stderr="nm: invalid binary"),
    )
    with pytest.raises(ValueError, match="invalid binary"):
        checker.check_symbols(binary, require_nm=True)

    # Empty .symtab output falls back to dynamic symbols (-D -u); empty on both fails closed.
    monkeypatch.setattr(
        checker.subprocess,
        "run",
        lambda cmd, **_kw: subprocess.CompletedProcess(
            cmd, 0, stdout="                 U printf@GLIBC_2.2.5\n" if "-D" in cmd else "", stderr=""
        ),
    )
    fallback = checker.check_symbols(binary, require_nm=True)
    assert fallback["checked"] is True and fallback["undefined_symbol_count"] == 1

    monkeypatch.setattr(
        checker.subprocess,
        "run",
        lambda cmd, **_kw: subprocess.CompletedProcess(cmd, 0, stdout="", stderr="nm: no symbols"),
    )
    with pytest.raises(ValueError, match="no undefined symbols"):
        checker.check_symbols(binary, require_nm=True)


def test_check_cli_boundaries_rejects_wrong_exit_code_or_message(tmp_path, monkeypatch):
    binary = tmp_path / "sync2w-worker"
    binary.write_bytes(b"stub")
    monkeypatch.setattr(
        checker.subprocess,
        "run",
        lambda cmd, **_kw: subprocess.CompletedProcess(cmd, 0, stdout="", stderr=""),
    )
    with pytest.raises(ValueError, match="did not reject"):
        checker.check_cli_boundaries(binary)


def test_ci_workflow_verifies_companion_worker_on_x86_64_and_arm64():
    ci = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    job = ci["jobs"]["companion-worker"]
    runners = {entry["runner"] for entry in job["strategy"]["matrix"]["include"]}
    assert runners == {"ubuntu-24.04", "ubuntu-24.04-arm"}
    test_checkout = ci["jobs"]["test"]["steps"][0]["uses"]
    assert job["steps"][0]["uses"] == test_checkout
    commands = "\n".join(step.get("run", "") for step in job["steps"])
    assert "tools/check_scout_companion_worker.py --compiler gcc --require-nm" in commands
