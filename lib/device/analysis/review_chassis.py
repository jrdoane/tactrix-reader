#!/usr/bin/env python3
"""Compare axle travel, steering activity and cranking in local raw captures.

From lib/device, run python3 analysis/review_chassis.py [recordings directory].
Uses Python 3.10+ and the standard library. Reads raw.bin only.
"""

import argparse
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from pathlib import Path
from statistics import correlation, linear_regression, mean
from struct import unpack

from review_remaining import frames, signed


def axle_windows(series, counts):
    """Pair consecutive visible 0D0 updates with the intervening 0D4 frames."""
    wheels = series[0x0D4]
    previous = start = None
    for t, data in series[0x0D0]:
        word = int.from_bytes(data[4:6], "little")
        if previous is None:
            previous = word
        if previous == word:
            continue
        previous = word
        end = bisect_left(wheels, (t,))
        counts["updates"] += 1
        # The time at which the first observed word was written is unknown.
        if start is not None:
            samples = wheels[start:end]
            if not samples or any(b[0] - a[0] > 30_000 for a, b in zip(samples, samples[1:])):
                counts["gaps"] += 1
            else:
                fl, fr, rl, rr = map(sum, zip(*(unpack("<4H", b) for _, b in samples)))
                # One wheel count at 0.05625 km/h for 20 ms covers 1/3200 m.
                front, rear = (fl + fr) / 6400, (rl + rr) / 6400
                if 50 <= front <= 70:
                    high, low = word >> 10, signed(word & 1023, 10)
                    yield high - low, front - rear
                else:
                    counts["other lengths"] += 1
        start = end


def axle_report(rows):
    if len(rows) < 2:
        return
    x, y = zip(*rows)
    if len(set(x)) < 2 or len(set(y)) < 2:
        return
    errors = [abs(0.02 * value - distance) for value, distance in rows]
    fit = linear_regression(x, y)
    print(f"  Axles n={len(rows)}, r={correlation(x, y):.4f}, "
          f"slope={100 * fit.slope:.3f} cm/count, intercept={100 * fit.intercept:.2f} cm,"
          f" mean absolute error={100 * mean(errors):.2f} cm,"
          f" within 2 cm={sum(e <= 0.02 + 1e-10 for e in errors)}")


def steering(series):
    """Use the two 371 angles bracketing each 370 timestamp, offline only."""
    angles = series[0x371]
    counts = Counter()
    for t, data in series[0x370]:
        j = bisect_right(angles, (t + 1,))
        if not 0 < j < len(angles):
            continue
        (before, a), (after, b) = angles[j-1:j+1]
        if not 18_000 <= after - before <= 22_000:
            continue
        delta = int.from_bytes(b[5:7], "little") - int.from_bytes(a[5:7], "little")
        moving = abs(signed(delta, 16)) >= 8
        loaded = abs(signed(data[4], 8)) >= 24
        flag = bool(data[3] & 64)
        counts["matched"] += 1
        counts["set"] += flag
        counts["torque errors"] += flag != loaded
        counts["motion errors"] += flag != moving
        counts["false positives"] += (loaded or moving) and not flag
        counts["false negatives"] += flag and not (loaded or moving)
    return counts


def start_events(series):
    counts = Counter()
    for can_id, active in [(0x002, lambda b: not b[3] & 1),
                           (0x0D3, lambda b: bool(b[1] & 64))]:
        state = False
        for t, b in series[can_id]:
            if can_id == 0x002:
                counts["002 frames"] += 1
                counts["002 low"] += active(b)
            if active(b) != state:
                state = active(b)
                print(f"  {can_id:03X} {'begin' if state else 'end'} at {t} us")
    return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path, nargs="?",
                        default=Path.home() / ".tactrix-reader/recordings")
    path = parser.parse_args().path
    files = [path / "raw.bin"] if (path / "raw.bin").is_file() else sorted(path.glob("*/raw.bin"))
    if not files:
        parser.error(f"No raw recordings in {path}")
    totals = Counter()
    pooled, shifted = [], []
    for raw in files:
        print(raw.parent.name)
        series = defaultdict(list)
        for t, can_id, b in frames(raw):
            if can_id >= 0x700:
                continue
            totals["broadcast frames"] += 1
            if can_id in (0x002, 0x0D0, 0x0D3, 0x0D4, 0x370, 0x371):
                if series[can_id] and t < series[can_id][-1][0]:
                    raise ValueError(f"Timestamp wrap or jump in {raw}")
                series[can_id].append((t, b))
        rows = list(axle_windows(series, totals))
        axle_report(rows)
        pooled.extend(rows)
        shifted.extend((a[0], b[1]) for a, b in zip(rows, rows[1:]))
        counts = steering(series)
        print("  Steering", dict(counts))
        totals.update(counts)
        totals.update(start_events(series))
    print("All recordings", dict(totals))
    axle_report(pooled)
    print("Small differences only (up to five counts)")
    axle_report([(x, y) for x, y in pooled if abs(x) <= 5])
    if len(shifted) > 1 and all(len(set(col)) > 1 for col in zip(*shifted)):
        print(f"Correlation with next retained window within drive: {correlation(*zip(*shifted)):.4f}")


if __name__ == "__main__":
    main()
