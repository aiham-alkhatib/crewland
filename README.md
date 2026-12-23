<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="site/brand/crewland-wordmark-dark.png">
    <img src="site/brand/crewland-wordmark-light.png" alt="Crewland" width="440">
  </picture>
</p>

# Crewland

Crewland runs a team of AI agents as a small company, with every hand-off recorded and replayable.

One manager reads the request, splits it, and hands each member a brief: a goal, a deliverable and
bounds. Members work in their own fresh context with only the tools their role allows. A SQLite
ledger decides who may task whom, and enforces budgets, how many members work at once, and deadlines.
Every state change goes to a run log, and a static page replays that log: the Build department works
on Pirate Island, the Design department in Mermaid City, and porters carry each hand-off between
members.

It runs on [`claude-agent-sdk`](https://pypi.org/project/claude-agent-sdk/): the members are SDK
subagents, and hooks on the Agent tool check each brief against the ledger before a member starts.

[![Pirate Island at work: the org tree on the left, the porters carrying hand-offs in the middle](media/crewland-explainer-poster.jpg)](media/crewland-explainer.mp4)

*A 75-second explainer, with voice and captions (`media/crewland-explainer.mp4`): the request, the
two departments, the ledger refusing a busy member, the inside of one member, and the numbers of
the real run below.*

## A real run, recorded

`recordings/two-departments/` is one live run of the example job, unedited:

- the job: build `short_duration(seconds)` in Python, with unit tests, a README section, a one-page
  card with its icon, and a manifest;
- the model: `claude-haiku-5-5` for the manager and all nine members, six in Build and three in Design;
- the cost the SDK reported: $0.0197, with a $1 cap (the SDK's own estimate at API list prices, not a bill);
- the log: 112 events, and all nine members worked;
- the team's result: all six files, and 13 unit tests, all passing.

The log also holds three real refusals. The manager briefed the docs writer, the reviewer and the
designer while each was still busy, and the ledger turned those briefs down (`member_busy`); the
manager sent each brief again once the member was free. Each member's result file is in the
recording, and its SHA-256 matches the hash in the log. The page checks that hash when it shows the
file. `recordings/second-run/` and `recordings/first-run/` are two earlier runs with Build only.

To watch it, serve the repository root and open the page:

```
python -m http.server 8000 --bind 127.0.0.1
```

Then go to `http://127.0.0.1:8000/site/`, and add `?lang=ar` for Arabic. `site/README.md` explains
how to follow your own run live.

## Run it

Python 3.10 or newer; tested on Python 3.14 on Windows.

```
pip install -r requirements.txt
python run_example.py --dry-run
```

`--dry-run` uses a fake engine: no network, no cost. A live run needs a spend cap, and it asks for
`yes` before anything starts:

```
python run_example.py --max-budget-usd 1
```

The SDK starts the bundled Claude Code CLI, which uses its own login or an API key from the
environment. Runs go to `results/`. The tests use fakes only:

```
python -m unittest discover -s tests
```

## How it is built

| File | What it does |
|---|---|
| `company_store.py` | The ledger: who may task whom, budgets, leases, deadlines, and what happened to each task. It is the only place those facts are written. |
| `company_service.py` | Sessions and the worker step. It decides who is calling, so a brief cannot claim to come from the manager. |
| `company_sdk.py` | The company on `claude-agent-sdk`: one subagent per member, with hooks that check each brief and each tool call against the ledger. |
| `company_manager.py` | The manager's loop for engines other than the SDK, with the limits a model cannot talk its way past. |
| `company_tools.py` | Guarded tools for members: a work folder per job, with list, read, write and run by role. |
| `company_log.py` | The run log: one JSON line per event, with the text redacted and capped. |
| `run_example.py` | The example job, as a dry run or a live run. |
| `site/` | The replay page: plain HTML, CSS and JavaScript, with no build step. |

Members get no tools unless they are given some through one extension point
(`MemberSetup.member_servers`). Each member's tools are an in-process MCP server, and a hook lets
only that member call them. The roles:

| Role | Tools |
|---|---|
| researcher, reviewer | list and read files |
| tester | list and read files, run Python tests and scripts |
| docs writer, packer | list, read and write files |
| coder | list, read and write files, run Python tests and scripts |

## Limits

`run_command` is not a sandbox. It runs only `python -m unittest`, `python -m py_compile` and
`python FILE.py` inside the work folder, with a scrubbed environment, a timeout and an output cap.
On Windows the whole process tree runs in a Job Object, capped at 1 GB of memory and 16 processes,
and is killed when the command ends. The code still runs as your own user, and nothing blocks the
network or files outside the work folder. Run live jobs only on a machine where that is acceptable.

## License

Apache License 2.0; see `LICENSE` and `NOTICE`. The art in `site/art/` is under the same license.
