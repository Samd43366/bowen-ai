"""Load the demo corpus (the fictional Palmgrove Estates Ltd) into the shared demo library.

    python -m scripts.seed_demo                # seed demo_corpus/
    python -m scripts.seed_demo --wipe         # remove existing demo documents first
    python -m scripts.seed_demo --fixtures     # also load eval/fixtures (prompt-injection test file)

Re-running is safe: documents are keyed by the `doc_id` in their front matter and replaced in place.
"""
import argparse
import asyncio
import re
import sys
from pathlib import Path

from app import db
from app.services.ingest import ingest
from app.services.sessions import DEMO_OWNER

ROOT = Path(__file__).resolve().parent.parent
_FRONT = re.compile(r"\A---\s*\n(.*?)\n---\s*\n", re.DOTALL)


def parse_front_matter(raw: str) -> tuple[dict, str]:
    m = _FRONT.match(raw)
    if not m:
        return {}, raw
    meta = {}
    for line in m.group(1).splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            meta[k.strip()] = v.strip()
    return meta, raw[m.end():]


def load_dir(directory: Path) -> list[dict]:
    docs = []
    for path in sorted(directory.glob("*.md")):
        meta, body = parse_front_matter(path.read_text(encoding="utf-8"))
        key = meta.get("doc_id") or path.stem
        docs.append({"key": key, "title": meta.get("title") or path.stem, "text": body, "filename": path.name,
                     "size": path.stat().st_size})
    return docs


async def seed(directories: list[Path], wipe: bool = False) -> int:
    if wipe:
        async with db.get_pool().acquire() as conn:
            await conn.execute("DELETE FROM documents WHERE owner = $1", DEMO_OWNER)
    count = 0
    for directory in directories:
        for d in load_dir(directory):
            res = await ingest(owner=DEMO_OWNER, title=d["title"], doc_key=d["key"], text=d["text"],
                               filename=d["filename"], size_bytes=d["size"], replace=True)
            print(f"  {d['key']:<8} {d['title']:<45} {res.get('n_chunks', '?')} chunks")
            count += 1
    return count


async def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dir", type=Path, default=ROOT / "demo_corpus")
    ap.add_argument("--fixtures", action="store_true", help="also load eval/fixtures (injection test file)")
    ap.add_argument("--wipe", action="store_true", help="delete existing demo documents first")
    args = ap.parse_args()
    dirs = [args.dir] + ([ROOT / "eval" / "fixtures"] if args.fixtures else [])
    await db.init_pool()
    await db.init_schema()
    try:
        n = await seed(dirs, args.wipe)
    finally:
        await db.close_pool()
    print(f"Seeded {n} document(s).")


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
