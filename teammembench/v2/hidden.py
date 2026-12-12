"""The hidden test set: kept out of the public repo in plain text, committed only encrypted.

Layout of the plain folder: `v2/templates_hidden/<track>.hidden.json` (templates) and
`v2/templates_hidden/solvers/<track>_hidden.py` (their reference solutions, which reveal answers too).

The repository is public, so hidden templates (template number .05, about 20% of size L) live in plain text only in
`v2/templates_hidden/` (git-ignored) and in the committed archive `v2/hidden/hidden_set.tar.gz.enc`
(AES-256-CBC, PBKDF2 with 600,000 iterations, via the `openssl` command line, OpenSSL 3 or LibreSSL 3.1+).
`v2/hidden/MANIFEST.json` lists each template id and the SHA-256 of its file, so anyone holding the passphrase
can check the decrypted set is the one that was frozen, and anyone without it learns nothing but the ids.

    TMB_HIDDEN_PASSPHRASE=... python -m teammembench.v2 hidden encrypt   # templates_hidden/ -> archive + manifest
    TMB_HIDDEN_PASSPHRASE=... python -m teammembench.v2 hidden decrypt   # archive -> templates_hidden/, verified
    python -m teammembench.v2 hidden verify                              # templates_hidden/ matches the manifest

The passphrase is never written to disk by these commands and never passed on a command line (it goes to openssl
through an environment variable of the child process only). Use with the matrix: `--size L --hidden-dir
v2/templates_hidden`. The preregistration freezes the manifest hash; publish the passphrase after the run.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tarfile

ROOT = Path(__file__).resolve().parents[2]
PLAIN = ROOT / "v2" / "templates_hidden"
ARCHIVE = ROOT / "v2" / "hidden" / "hidden_set.tar.gz.enc"
MANIFEST = ROOT / "v2" / "hidden" / "MANIFEST.json"
ITER = "600000"


def _passphrase() -> str:
    p = os.environ.get("TMB_HIDDEN_PASSPHRASE", "")
    if len(p) < 16:
        raise SystemExit("set TMB_HIDDEN_PASSPHRASE (at least 16 characters) in the environment")
    return p


def _openssl(args: list[str], data: bytes) -> bytes:
    env = {**os.environ, "TMB_PASS": _passphrase()}
    proc = subprocess.run(["openssl", "enc", *args, "-aes-256-cbc", "-pbkdf2", "-iter", ITER, "-md", "sha256",
                           "-pass", "env:TMB_PASS"], input=data, capture_output=True, env=env, check=False)
    if proc.returncode != 0:
        raise SystemExit(f"openssl failed (wrong passphrase?): {proc.stderr.decode(errors='replace')[-300:]}")
    return proc.stdout


def manifest_of(folder: Path) -> dict:
    from teammembench.v2.templates import load_templates, template_sha256

    files = sorted(p for p in folder.rglob("*") if p.is_file() and p.suffix in (".json", ".py", ".md")
                   and "__pycache__" not in p.parts)
    ts = load_templates(folder)
    return {"schema": "teammembench.hidden_manifest.v1",
            "files": {str(p.relative_to(folder)): hashlib.sha256(p.read_bytes()).hexdigest() for p in files},
            "templates": {t["template_id"]: template_sha256(t) for t in sorted(ts, key=lambda t: t["template_id"])}}


def manifest_hash(m: dict) -> str:
    return hashlib.sha256(json.dumps(m, sort_keys=True).encode()).hexdigest()


def encrypt(plain: Path = PLAIN, archive: Path = ARCHIVE, manifest: Path = MANIFEST) -> dict:
    files = sorted(p for p in plain.rglob("*") if p.is_file() and p.suffix in (".json", ".py", ".md")
                   and "__pycache__" not in p.parts)
    if not files:
        raise SystemExit(f"no templates in {plain}")
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz", format=tarfile.PAX_FORMAT) as tar:
        for p in files:
            info = tarfile.TarInfo(str(p.relative_to(plain)))
            data = p.read_bytes()
            info.size, info.mtime, info.mode = len(data), 0, 0o644
            tar.addfile(info, io.BytesIO(data))
    archive.parent.mkdir(parents=True, exist_ok=True)
    archive.write_bytes(_openssl(["-e", "-salt"], buf.getvalue()))
    m = manifest_of(plain)
    manifest.write_text(json.dumps({**m, "manifest_sha256": manifest_hash(m)}, indent=2) + "\n", encoding="utf-8")
    return m


def decrypt(plain: Path = PLAIN, archive: Path = ARCHIVE, manifest: Path = MANIFEST) -> dict:
    data = _openssl(["-d"], archive.read_bytes())
    plain.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        for m in tar.getmembers():
            if not m.isfile() or m.name.startswith("/") or ".." in Path(m.name).parts:
                raise SystemExit(f"refusing archive member {m.name!r}")
            out = plain / m.name
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(tar.extractfile(m).read())  # type: ignore[union-attr]
    return verify(plain, manifest)


def verify(plain: Path = PLAIN, manifest: Path = MANIFEST) -> dict:
    want = json.loads(manifest.read_text(encoding="utf-8"))
    got = manifest_of(plain)
    bad = [k for k in ("files", "templates") if got[k] != want[k]]
    if bad:
        raise SystemExit(f"hidden set in {plain} does not match {manifest}: {', '.join(bad)} differ")
    return got


def main(argv: list[str]) -> int:
    cmd = argv[0] if argv else "verify"
    if cmd == "encrypt":
        m = encrypt()
        print(f"encrypted {len(m['files'])} files ({len(m['templates'])} templates) to {ARCHIVE}; "
              f"manifest {MANIFEST} sha256 {manifest_hash(m)}")
    elif cmd == "decrypt":
        m = decrypt()
        print(f"decrypted and verified {len(m['templates'])} templates into {PLAIN}")
    elif cmd == "verify":
        m = verify()
        print(f"{PLAIN} matches the manifest ({len(m['templates'])} templates)")
    else:
        raise SystemExit("usage: hidden encrypt|decrypt|verify")
    return 0
