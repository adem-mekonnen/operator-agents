"""Generate evidence/manifest.json with SHA-256 hashes for every file in evidence/."""
import hashlib, json, pathlib

def sha256(p: pathlib.Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()

def main() -> None:
    root = pathlib.Path(__file__).resolve().parent.parent
    ev = root / "evidence"
    out = {}
    for p in sorted(ev.iterdir()):
        if p.is_file() and p.name != "manifest.json":
            out[p.name] = {"sha256": sha256(p), "bytes": p.stat().st_size}
    (ev / "manifest.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
    print(f"hashed {len(out)} files -> evidence/manifest.json")

if __name__ == "__main__":
    main()