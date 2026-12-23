# The replay page

A static page that replays one real run of Crewland: the manager, the Build department on Pirate
Island (one character per member, porters carrying every hand-off), and the Design department in
Mermaid City, which had no work in this run. Click a character or a row to see its brief, its log
lines in order, its result file and the work files it wrote.

Serve it from the repository root, so the page can read `recordings/`:

```
python -m http.server 8000 --bind 127.0.0.1
```

Then open `http://127.0.0.1:8000/site/`. Add `?lang=ar` for Arabic.

## Watching your own run

While `run_example.py` runs, open the page on its log with `live=1`. The page reads the log again
every 1.5 seconds and follows the new lines:

```
http://127.0.0.1:8000/site/?log=../results/<run folder>/<company>/run.jsonl&live=1
```

The `log` path is relative to the page and must stay on the same server. Nothing is ever sent
anywhere; the page only reads files.

## What is where

- `index.html`, `css/page.css`, `js/` - the page. `js/run.js` reads and checks the log (a bad line
  is skipped and reported), `js/i18n.js` holds every word of the interface in English and Arabic.
- `runs.json` - the recorded runs: the log, plus what the log itself does not carry (the model,
  the cost the SDK reported, the work folder).
- `art/` - the sprites, as WebP. `tools/make_art.py` makes them again from the source art:
  `python site/tools/make_art.py --island <island sprites> --city <mermaid city art>`.
