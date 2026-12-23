# short_duration

Formats a non-negative integer number of seconds as a short duration string.

## Usage

```python
from duration import short_duration

short_duration(0)       # '0s'
short_duration(59)      # '59s'
short_duration(60)      # '1m 00s'
short_duration(3661)    # '1h 01m'
short_duration(100000)  # '27h 46m'
```

## Output format

- Under 60 seconds: `"{s}s"`, no padding (e.g. `0s`, `59s`).
- 60 to 3599 seconds: `"{m}m {ss}s"`, seconds zero-padded (e.g. `1m 00s`, `59m 59s`).
- 3600 seconds and up: `"{h}h {mm}m"`, minutes zero-padded, seconds dropped (e.g. `1h 00m`, `27h 46m`).

## Errors

- `TypeError` if the input is not an `int`. `bool` (`True`, `False`) and `float` (including `60.0`) are rejected.
- `ValueError` if the input is negative.

## Tests

Run from the work folder:

```
python -m unittest discover -v
```
