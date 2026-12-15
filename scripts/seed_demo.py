"""Load the fictional "Northgate University" sample documents into the database.

    python -m scripts.seed_demo                 # load sample_docs/
    python -m scripts.seed_demo --dir some/dir  # load your own .md/.txt files (same front matter)

Each file starts with front matter (title, category, allow_download). Re-running replaces
documents with the same title, so it is safe to repeat.
"""
import argparse
import asyncio
import re
import sys
from pathlib import Path

from app import db
from app.services.ingest import create_document, process_document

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


async def seed(directory: Path) -> int:
    count = 0
    for path in sorted([*directory.glob("*.md"), *directory.glob("*.txt")]):
        meta, body = parse_front_matter(path.read_text(encoding="utf-8"))
        title = meta.get("title") or path.stem
        await db.get_pool().execute("DELETE FROM documents WHERE title = $1", title)
        doc_id = await create_document(
            title=title, category=meta.get("category", "General"), filename=path.name,
            content_type="text/markdown", data=body.encode(), uploaded_by=None,
            allow_download=meta.get("allow_download", "false").lower() == "true",
        )
        await process_document(doc_id)
        row = await db.get_pool().fetchrow("SELECT status, n_chunks, error FROM documents WHERE id = $1", doc_id)
        print(f"  {title:<40} {row['status']:<8} {row['n_chunks']} passages {row['error'] or ''}")
        count += 1
    return count


async def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dir", type=Path, default=ROOT / "sample_docs")
    args = ap.parse_args()
    await db.init_pool()
    await db.init_schema()
    try:
        n = await seed(args.dir)
    finally:
        await db.close_pool()
    print(f"Loaded {n} document(s).")


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
