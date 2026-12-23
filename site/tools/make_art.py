"""Copies the sprites the replay page uses into site/art/, converted from PNG to WebP.

Run it by hand when the source art changes; the page never runs it.

    python site/tools/make_art.py --island <island sprite folder> --city <mermaid study folder>

Only the files in ART are read, and the source folders are never written to. Alpha is kept
lossless (alpha_quality=100) so the cut-outs and the alpha-only frame detection in the page stay
exact; the colour is lossy at a quality chosen per file kind. Sprite sheets are halved: the page
draws a frame at well under half its source size even on a 2x screen, and reads the scale back
from each image, so only the two backgrounds keep their full size. The sizes before and after
are printed at the end.
"""
from __future__ import annotations

import argparse
import io
import sys
from pathlib import Path

from PIL import Image

HERE = Path(__file__).resolve().parent
OUT = HERE.parent / "art"

#: (world, source file, file in site/art/<world>/, colour quality, scale)
ART = [
    ("island", "land-selected-style-01.png", "land.webp", 90, 1.0),
    ("island", "workstations.png", "workstations.webp", 88, 0.5),
    ("island", "scout.png", "scout.webp", 86, 0.5),
    ("island", "cook.png", "cook.webp", 86, 0.5),
    ("island", "fisher-smooth.png", "fisher-smooth.webp", 86, 0.5),
    ("island", "judge.png", "judge.webp", 86, 0.5),
    ("island", "scale.png", "scale.webp", 86, 0.5),
    ("island", "pack.png", "pack.webp", 86, 0.5),
    ("island", "walk-porter-v3.png", "walk-porter.webp", 86, 0.5),
    ("island", "walk-porter2-v3.png", "walk-porter2.webp", 86, 0.5),
    ("island", "walk-porter3-v2.png", "walk-porter3.webp", 86, 0.5),
    ("island", "walk-cook-v3.png", "walk-cook.webp", 86, 0.5),
    ("island", "walk-fisher-v3.png", "walk-fisher.webp", 86, 0.5),
    ("island", "walk-judge-v3.png", "walk-judge.webp", 86, 0.5),
    ("island", "walk-scout-v3.png", "walk-scout.webp", 86, 0.5),
    ("island", "walk-pack-v3.png", "walk-pack.webp", 86, 0.5),
    ("island", "walk-scale-v3.png", "walk-scale.webp", 86, 0.5),
    ("island", "rest-porter-v2.png", "rest-porter.webp", 86, 0.5),
    ("island", "rest-porter2-v2.png", "rest-porter2.webp", 86, 0.5),
    ("island", "rest-porter3-v2.png", "rest-porter3.webp", 86, 0.5),
    ("island", "rest-cook-v2.png", "rest-cook.webp", 86, 0.5),
    ("island", "rest-fisher-v2.png", "rest-fisher.webp", 86, 0.5),
    ("island", "rest-judge-v2.png", "rest-judge.webp", 86, 0.5),
    ("island", "rest-scout-v2.png", "rest-scout.webp", 86, 0.5),
    ("island", "rest-pack-v2.png", "rest-pack.webp", 86, 0.5),
    ("island", "rest-scale-v2.png", "rest-scale.webp", 86, 0.5),
    ("city", "tree-pool-expanded-v2.png", "tree-pool.webp", 90, 1.0),
    ("city", "city-empty-workstations.png", "city-empty-workstations.webp", 88, 0.5),
    ("city", "city-wildlife.png", "city-wildlife.webp", 88, 0.5),
    ("city", "purple-singing-v2-a.png", "purple-singing-a.webp", 86, 0.5),
    ("city", "purple-singing-v2-b.png", "purple-singing-b.webp", 86, 0.5),
    ("city", "leisure-copper.png", "leisure-copper.webp", 86, 0.5),
    ("city", "leisure-teal.png", "leisure-teal.webp", 86, 0.5),
    ("city", "leisure-navy.png", "leisure-navy.webp", 86, 0.5),
    ("city", "leisure-fair.png", "leisure-fair.webp", 86, 0.5),
    ("city", "leisure-scribe.png", "leisure-scribe.webp", 86, 0.5),
    ("city", "leisure-pigment.png", "leisure-pigment.webp", 86, 0.5),
    ("city", "leisure-mosaic.png", "leisure-mosaic.webp", 86, 0.5),
    # work and swim sheets of the three mermaids the design members stand for (run.js DESIGN)
    ("city", "purple-coral-work-8-city-transparent.png", "work-purple.webp", 86, 0.5),
    ("city", "pigment-work-8.png", "work-pigment.webp", 86, 0.5),
    ("city", "navy-pearl-inspection-8-padded.png", "work-navy.webp", 86, 0.5),
    ("city", "swim-purple-8.png", "swim-purple.webp", 86, 0.5),
    ("city", "swim-pigment-8.png", "swim-pigment.webp", 86, 0.5),
    ("city", "swim-navy-8.png", "swim-navy.webp", 86, 0.5),
]


def convert(source: Path, quality: int, scale: float) -> bytes:
    with Image.open(source) as im:
        im.load()
        keep_alpha = im.mode in ("RGBA", "LA", "PA") or "transparency" in im.info
        im = im.convert("RGBA" if keep_alpha else "RGB")
        if scale != 1.0:
            size = (round(im.width * scale), round(im.height * scale))
            # premultiplied, so the colour of transparent pixels does not bleed into the edges
            im = im.convert("RGBa").resize(size, Image.LANCZOS).convert("RGBA") if keep_alpha else im.resize(size, Image.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, "WEBP", quality=quality, alpha_quality=100, method=6, exact=False)
    data = buf.getvalue()
    with Image.open(io.BytesIO(data)) as back:
        if keep_alpha and back.mode != "RGBA":
            raise SystemExit(f"{source.name}: alpha was lost in the WebP")
    return data


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--island", required=True, type=Path, help="folder with the island sprites")
    p.add_argument("--city", required=True, type=Path, help="folder with the mermaid city art")
    args = p.parse_args(argv)
    roots = {"island": args.island, "city": args.city}
    before = after = 0
    for world, name, dest, quality, scale in ART:
        source = roots[world] / name
        if not source.is_file():
            print(f"missing: {world}/{name}", file=sys.stderr)
            return 1
        data = convert(source, quality, scale)
        target = OUT / world / dest
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "wb") as fh:
            fh.write(data)
        before += source.stat().st_size
        after += len(data)
        print(f"{world}/{dest}: {source.stat().st_size / 1024:.0f} KB -> {len(data) / 1024:.0f} KB")
    print(f"total: {before / 1048576:.2f} MB PNG -> {after / 1048576:.2f} MB WebP, {len(ART)} files")
    return 0


if __name__ == "__main__":
    sys.exit(main())
