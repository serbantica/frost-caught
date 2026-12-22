# Criteria change log

Every change to a criterion or a threshold, with the level at which it was made (charter §6). A threshold is never lowered silently.

| Date | Criterion | Before → after | Level (implementation / criteria / intent) | Reason |
|---|---|---|---|---|
| 2026-12-19 | C1–C6 | none → as in README section C | criteria | Agreed with the intent owner in the blueprint. C2 first proposed as ">= 50% fewer needless starts than fixed thresholds"; replaced by FAR <= 0.10 because 50% had no published source. |
| 2026-12-19 | Safety net | fixed -1 °C → stage critical temperature + 0.5 °C | implementation | First run: a fixed net started protection on 73 dormant-season nights where no bud was at risk. The net stays classic automation that no agent can block; it now reads the published stage table. |
| 2026-12-19 | C5 (controller faults) | deadline = first crossing of the critical temperature → the next reading after the start command | implementation | A controller fault can only show once a start is commanded. |
| 2026-12-19 | Configuration | vineyard first → apple orchard first, vineyard second | criteria | No night in 16 springs crossed the grape critical temperature, so C1 had no events to test. Confirmed by the owner (2026-12-19: "the more critical scenario, where the software is needed"). |
| 2026-12-19 | Sensor registry | invented altitudes (131–262 m, not matching the ground there: 149–164 m) → positions on a real north-facing slope above a flat hollow, about 2 km away; altitude, slope and aspect read from the Copernicus DEM, offsets unchanged | implementation | Owner asked for a light relief map behind the sensors; the relief had to be the real one. C1–C6 results unchanged. |
| 2026-12-22 | C2 (definition) | open: strict, or "within 1 °C of critical" is not needless → strict, unchanged; near misses reported beside the result | criteria | Decided by the intent owner. The 10% threshold comes from studies that count false alarms strictly; changing the definition after seeing the result would move the goalposts. C2 stays failing (FAR 0.23). |
