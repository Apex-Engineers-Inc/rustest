"""Print ``_fallback.CHECKED`` entries for pytest plugin wheels, once a release is checked.

    uv pip download --no-deps syrupy==7.1.0 -d wheels   # or: pip download --no-deps ...
    uv run python scripts/plugin_fingerprints.py wheels/*.whl

Each wheel is read as data, never imported: its ``pytest11`` entry points and the
fingerprint of each plugin's code (``_fallback.plugin_fingerprint``). Paste a line into
``CHECKED``, replacing the plugin's newest checked release and adding the fingerprint to
the ones it has.
"""

from __future__ import annotations

import os
import sys
import tempfile
import zipfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "python"))

from rustest._fallback import entry_module, plugin_fingerprint  # noqa: E402


def main(wheels: list[str]) -> None:
    for wheel in wheels:
        version = os.path.basename(wheel).split("-")[1]
        with zipfile.ZipFile(wheel) as archive, tempfile.TemporaryDirectory() as root:
            archive.extractall(root)
            info = next(n for n in archive.namelist() if n.endswith(".dist-info/entry_points.txt"))
            text = archive.read(info).decode()
            if "[pytest11]" not in text:
                print(f"    # {os.path.basename(wheel)}: no pytest11 entry point")
                continue
            names = [
                line.partition("=")[0].strip()
                for line in text.split("[pytest11]", 1)[-1].split("[", 1)[0].splitlines()
                if "=" in line
            ]
            for name in names:
                module = entry_module(text, name) or ""
                print(
                    f'    "{name}": ("{version}",'
                    + f' frozenset({{"{plugin_fingerprint(root, module)}"}})),'
                )


if __name__ == "__main__":
    main(sys.argv[1:])
