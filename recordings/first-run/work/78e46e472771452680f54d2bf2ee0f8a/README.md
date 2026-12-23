# duration

## short_duration

`short_duration(seconds)` formats a whole, non-negative `int` number of seconds as a short string.

**Format rules**

- Under 60 s: seconds only, e.g. `42s`.
- 60 to 3599 s: minutes unpadded, seconds two digits, e.g. `3m 03s`.
- 3600 s and up: hours unpadded, minutes two digits, seconds dropped, e.g. `1h 05m`. Hours are not capped at 24, so `86400` gives `24h 00m`.

**Example**

```python
from duration import short_duration

print(short_duration(42))     # 42s
print(short_duration(183))    # 3m 03s
print(short_duration(3900))   # 1h 05m
print(short_duration(86400))  # 24h 00m
```

**Error behaviour**

- A negative `int` raises `ValueError`.
- A float, `bool`, `None` or any other non-`int` type raises `TypeError`.
