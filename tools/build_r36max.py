"""Build a Quartermaster ZIP that can be unpacked into the handheld's Ports directory."""

import argparse
import json
from pathlib import Path, PurePosixPath, PureWindowsPath
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile


ROOT = Path(__file__).resolve().parents[1]
BUNDLE = Path("quartermaster-r36max")
CARDPUTER_ONLY = frozenset(("nodes/scout_status.py", "nodes/scout_usb.py", "nodes/scout_gpio.py",
                            "nodes/scout_poll.py", "nodes/scout_port.py", "nodes/scout_managed.py", "nodes/scout_profile.py",
                            "nodes/scout_companion.py", "nodes/scout_companion_profile.py", "nodes/scout_companion_transport.py",
                            "ui/scout_usb.py", "ui/scout_gpio.py", "ui/scout_link.py"))


def files(folder):
    for path in sorted(folder.rglob("*")):
        relative = path.relative_to(folder)
        # Scout Cap firmware and USB checks are specific to the CardputerZero.
        if relative.parts[:3] == ("assets", "node", "scout") or \
                relative.parts[:2] == ("vendor", "pingequa_sync2w") or relative.as_posix() in CARDPUTER_ONLY:
            continue
        if (path.is_file() and path.suffix != ".pyc" and "__pycache__" not in relative.parts
                and not any(part.startswith(".") for part in relative.parts)):
            yield path, relative


def add_wheels(bundle, wheels):
    names = set()
    for path in wheels:
        with ZipFile(path) as wheel:
            for info in wheel.infolist():
                filename = info.filename
                relative = PurePosixPath(filename)
                if (relative.is_absolute() or PureWindowsPath(filename).drive or "\\" in filename
                        or ".." in relative.parts or not relative.parts):
                    raise ValueError(f"Invalid wheel path in {path.name}: {filename}")
                if info.is_dir():
                    continue
                path_parts = relative.parts
                if path_parts[0].endswith(".data"):
                    if len(path_parts) < 3 or path_parts[1] not in ("purelib", "platlib"):
                        continue
                    relative = PurePosixPath(*path_parts[2:])
                destination = BUNDLE / "vendor" / relative
                key = destination.as_posix().casefold()
                if key in names:
                    raise ValueError(f"Duplicate wheel path in {path.name}: {filename}")
                names.add(key)
                bundle.writestr(destination.as_posix(), wheel.read(info))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "build", help="output directory")
    parser.add_argument("--wheels", type=Path, help="folder of Python wheels compatible with the handheld")
    args = parser.parse_args()
    wheels = sorted(args.wheels.glob("*.whl")) if args.wheels else []
    if args.wheels is not None and not wheels:
        parser.error("--wheels must point to a directory containing .whl files")

    args.out.mkdir(parents=True, exist_ok=True)
    output = args.out / "quartermaster-r36max.zip"
    with TemporaryDirectory(dir=args.out) as temporary:
        archive = Path(temporary) / output.name
        with ZipFile(archive, "w", ZIP_DEFLATED) as bundle:
            launcher = ROOT / "packaging" / "r36max" / "Quartermaster.sh"
            bundle.write(launcher, launcher.name)
            manifest = {
                "version": 2,
                "name": output.name,
                "items": [launcher.name, f"{BUNDLE}/"],
                "attr": {"title": "Quartermaster", "rtr": bool(wheels), "arch": ["aarch64"]},
            }
            bundle.writestr(f"{BUNDLE}/{BUNDLE}.port.json", json.dumps(manifest, indent=2) + "\n")
            bundle.write(ROOT / "LICENSE", BUNDLE / "LICENSE")
            for path, relative in files(ROOT / "quartermaster"):
                bundle.write(path, BUNDLE / "quartermaster" / relative)
            add_wheels(bundle, wheels)
        archive.replace(output)
    print(output)


if __name__ == "__main__":
    main()
