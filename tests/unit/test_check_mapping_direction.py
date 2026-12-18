"""check_mapping_direction: düz/takaslı karar, saat kayması seçimi, 2025 CSV profili."""

from __future__ import annotations

import numpy as np
import pandas as pd

from src.scripts import check_mapping_direction as cmd

HOURS = np.arange(24)
# gidiş akşam yavaş, dönüş sabah yavaş
EVENING = np.where((HOURS >= 16) & (HOURS <= 19), 35.0, 80.0)
MORNING = np.where((HOURS >= 7) & (HOURS <= 9), 40.0, 82.0)


def _p(speed) -> cmd.Profile:
    return cmd.Profile(np.asarray(speed, dtype=float), 20)


def test_decisions_straight_swapped_and_unclear():
    ref = {"A": _p(EVENING), "A_DONUS": _p(MORNING)}
    ok = cmd.compare("A", "A_DONUS", ref, {"A": _p(EVENING - 10), "A_DONUS": _p(MORNING - 10)})
    assert ok.decision == "uyumlu" and ok.r_straight == (1.0, 1.0)

    swapped = cmd.compare("A", "A_DONUS", ref, {"A": _p(MORNING), "A_DONUS": _p(EVENING)})
    assert swapped.decision == "takas şüphesi" and swapped.dr < -cmd.MIN_R_MARGIN

    same = cmd.compare("A", "A_DONUS", ref, {"A": _p(EVENING), "A_DONUS": _p(EVENING)})
    assert same.decision == "belirsiz"


def test_choose_shift_is_assignment_agnostic_and_prefers_zero_on_tie():
    def result(best):
        return cmd.PairResult("A", "A_DONUS", (1, 1), (1, 1), (best, best), (1, 1), (0, 0), (1, 1))

    assert cmd.choose_shift({0: [result(0.5)], -3: [result(0.9)], 3: [result(0.2)]}) == -3
    assert cmd.choose_shift({0: [result(0.7)], -3: [result(0.7)], 3: [result(0.7)]}) == 0


def test_reference_profile_reads_local_weekdays_and_applies_shift(tmp_path):
    days = pd.date_range("2025-11-03", "2025-11-09", freq="D")   # Pzt–Paz, tatil yok
    rows = [(d.date().isoformat(), f"{h:02d}:00:00", EVENING[h] if d.weekday() < 5 else 99.0)
            for d in days for h in HOURS]
    path = tmp_path / "a.csv"
    pd.DataFrame(rows, columns=["TARİH", "ZAMAN", "GIDISHIZ"]).to_csv(path, index=False)

    prof = cmd.reference_profile(path, 0)
    assert prof.days == 5 and np.allclose(prof.speed, EVENING)   # hafta sonu (99) dışarıda
    shifted = cmd.reference_profile(path, 3)
    assert shifted.speed[19] == 35.0 and shifted.speed[22] == 35.0 and shifted.speed[18] == 80.0
    assert cmd.amplitude(prof) == 45.0


def test_pairs_put_priority_first():
    codes = ["FSM_AVRUPA", "FSM_AVRUPA_DONUS", "KUMKAPI", "KUMKAPI_DONUS", "D100_KARTAL", "D100_KARTAL_DONUS",
             "D100_15TEMMUZ_AVRUPA", "D100_15TEMMUZ_AVRUPA_DONUS", "CAGLAYAN"]
    assert [f for f, _ in cmd.pairs_of(codes)] == ["D100_15TEMMUZ_AVRUPA", "D100_KARTAL", "KUMKAPI", "FSM_AVRUPA"]
