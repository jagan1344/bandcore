"""Time price_from_yield (10y G-Sec) for the engine under the given source folder.

    git archive pre-audit-2026-12-03 src | tar -x -C /some/empty/dir
    python -I audit/ab_timing.py /some/empty/dir/src
    python -I audit/ab_timing.py src
"""
import sys, time, statistics
from datetime import date
from decimal import Decimal
sys.path.insert(0, sys.argv[1])
from bondcore.engine.instruments import indian_gsec
from bondcore.engine.pricing import price_from_yield
b = indian_gsec("7.18% GS 2037", "7.18", date(2036, 7, 24))
for _ in range(50): price_from_yield(b, date(2026, 12, 4), 0.07)
ts = []
for _ in range(2000):
    t = time.perf_counter_ns(); price_from_yield(b, date(2026, 12, 4), 0.07); ts.append((time.perf_counter_ns() - t) / 1000)
print(sys.argv[1], "p50 us", round(statistics.median(ts), 1))
