"""Lock coverage invariant — every distribution named in ``backend/requirements.txt``
must appear (exact pin) in ``backend/requirements.lock``.

The release build installs from the lock (release.yml) while development uses the
``>=`` floors in requirements.txt. A name present in requirements.txt but missing
from the lock means the packaged app silently loses that dependency.
"""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REQUIREMENTS = ROOT / "backend" / "requirements.txt"
LOCK = ROOT / "backend" / "requirements.lock"


def _normalize(name: str) -> str:
    # PEP 503: runs of -, _, . are equivalent; case-insensitive.
    return re.sub(r"[-_.]+", "-", name.strip().lower())


def _requirement_names():
    names = []
    for raw in REQUIREMENTS.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        line = line.split("#", 1)[0].strip()  # strip inline comments
        if not line:
            continue
        line = line.split(";", 1)[0].strip()   # strip environment markers
        line = re.sub(r"\[[^\]]*\]", "", line)  # strip extras
        match = re.match(r"^([A-Za-z0-9._-]+)", line)
        if not match:
            continue
        names.append(_normalize(match.group(1)))
    return names


def _lock_names():
    names = set()
    for raw in LOCK.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "==" in line:
            name = line.split("==", 1)[0]
        elif " @ " in line:  # direct reference: name @ url
            name = line.split(" @ ", 1)[0]
        else:  # bare pin or editable line — take the leading name token
            name = re.match(r"^([A-Za-z0-9._-]+)", line)
            if name is None:
                continue
            name = name.group(1)
        names.add(_normalize(name))
    return names


def test_requirements_txt_names_are_all_in_lock():
    required = _requirement_names()
    assert required, "no requirement names parsed from backend/requirements.txt"
    locked = _lock_names()
    missing = sorted(set(required) - locked)
    assert not missing, (
        f"backend/requirements.lock is missing pins for requirements.txt entries: "
        f"{', '.join(missing)} — regenerate with .venv\\Scripts\\python -m pip freeze"
    )
