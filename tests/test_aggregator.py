import numpy as np
import pytest

from people_counter.aggregator import StatsAggregator, TrackAgeAggregator, weighted_median
from people_counter.config import age_group_for, age_group_labels

GROUPS = [0, 13, 18, 30, 45, 60]


def test_weighted_median_basic():
    assert weighted_median([10, 20, 30], [1, 1, 1]) == 20
    assert weighted_median([10, 20, 30], [1, 1, 10]) == 30
    assert weighted_median([10, 20], [1, 1]) == 15  # exact half -> average
    assert weighted_median([5], [0.3]) == 5


def test_weighted_median_robust_to_outlier():
    # one confident outlier does not drag the median like a mean would
    ages = [30, 31, 29, 32, 80]
    confs = [0.8, 0.8, 0.8, 0.8, 0.9]
    assert weighted_median(ages, confs) == 31


def test_weighted_median_errors():
    with pytest.raises(ValueError):
        weighted_median([], [])
    with pytest.raises(ValueError):
        weighted_median([1, 2], [0, 0])


def test_age_groups():
    assert age_group_labels(GROUPS) == ["0-12", "13-17", "18-29", "30-44", "45-59", "60+"]
    assert age_group_for(12.9, GROUPS) == "0-12"
    assert age_group_for(13, GROUPS) == "13-17"
    assert age_group_for(44.99, GROUPS) == "30-44"
    assert age_group_for(91, GROUPS) == "60+"


def test_track_confirmed_after_k_valid_samples():
    agg = TrackAgeAggregator(min_confidence=0.4, confirm_k=3, max_samples=5, groups=GROUPS)
    assert agg.estimate() is None
    assert not agg.add(25, 0.1, 0.0)  # weak -> ignored, never guessed
    agg.add(25, 0.9, 0.1)
    agg.add(27, 0.9, 0.2)
    est = agg.estimate()
    assert est is not None and not est.confirmed and est.n_samples == 2
    agg.add(26, 0.5, 0.3)
    est = agg.estimate()
    assert est.confirmed and est.age == 26 and est.group == "18-29"
    assert est.confidence == pytest.approx((0.9 + 0.9 + 0.5) / 3)


def test_track_stops_at_max_samples():
    agg = TrackAgeAggregator(0.0, 2, max_samples=3, groups=GROUPS)
    for i in range(10):
        agg.add(30 + i, 1.0, i)
    assert agg.n == 3 and not agg.wants_more


def test_stats_distribution_only_confirmed():
    s = StatsAggregator(GROUPS)
    t0 = 1_700_000_000.0  # 2023-11-14T22:13:20Z
    for tid in (1, 2, 3):
        s.add_unique(tid, t0 + tid)
    a = TrackAgeAggregator(0.0, 2, 10, GROUPS)
    a.add(35, 1, 0)
    s.set_age(1, a.estimate())  # not confirmed -> ignored
    a.add(37, 1, 1)
    s.set_age(1, a.estimate())  # confirmed (36) -> 30-44
    b = TrackAgeAggregator(0.0, 1, 10, GROUPS)
    b.add(8, 1, 0)
    s.set_age(2, b.estimate())
    s.add_crossing("in", t0 + 10)
    s.add_crossing("out", t0 + 3700)  # next hour
    snap = s.snapshot()
    assert snap["unique_people"] == 3
    assert snap["age_confirmed"] == 2
    assert snap["age_distribution"]["30-44"] == 1 and snap["age_distribution"]["0-12"] == 1
    assert snap["mean_age"] == pytest.approx((36 + 8) / 2)
    assert (snap["ins"], snap["outs"]) == (1, 1)
    hours = {h["hour"]: h for h in snap["hourly"]}
    assert hours["2023-11-14T22:00:00Z"]["unique_people"] == 3
    assert hours["2023-11-14T23:00:00Z"]["outs"] == 1
    assert s.counters() == {"current_in_frame": 0, "unique_people": 3, "ins": 1, "outs": 1}


def test_gender_weighted_vote_and_margin():
    a = TrackAgeAggregator(0.0, 3, 10, GROUPS, gender_min_margin=0.2)
    a.add(30, 1.0, 0, male_prob=0.9)
    a.add(31, 1.0, 1, male_prob=0.8)
    assert a.estimate().gender is None  # not confirmed yet (2 < K)
    a.add(32, 0.2, 2, male_prob=0.0)  # low-quality outlier weighs little
    est = a.estimate()
    assert est.male_prob == pytest.approx((0.9 + 0.8 + 0.0 * 0.2) / 2.2)
    assert est.gender == "M"

    unsure = TrackAgeAggregator(0.0, 2, 10, GROUPS, gender_min_margin=0.2)
    unsure.add(30, 1, 0, male_prob=0.55)
    unsure.add(30, 1, 1, male_prob=0.5)
    assert unsure.estimate().gender is None  # |2p-1| < margin -> unknown, never a guess

    no_gender = TrackAgeAggregator(0.0, 1, 10, GROUPS)
    no_gender.add(30, 1, 0)
    assert no_gender.estimate().male_prob is None and no_gender.estimate().gender is None


def test_gender_in_live_stats():
    s = StatsAggregator(GROUPS)
    t0 = 1_700_000_000.0
    for tid, p in ((1, 0.95), (2, 0.05), (3, 0.1)):
        s.add_unique(tid, t0)
        a = TrackAgeAggregator(0.0, 1, 10, GROUPS)
        a.add(30, 1, 0, male_prob=p)
        s.set_age(tid, a.estimate())
    snap = s.snapshot()
    assert snap["gender_distribution"] == {"M": 1, "F": 2}
    assert (snap["hourly"][0]["male"], snap["hourly"][0]["female"]) == (1, 2)


def test_male_probability_probs_and_logits():
    from people_counter.age_estimator import male_probability

    assert male_probability(np.array([[0.2, 0.8], [0.4, 0.6]])) == pytest.approx(0.7)
    assert male_probability(np.array([[0.0, 2.0]])) == pytest.approx(1 / (1 + np.exp(-2.0)))


def test_set_age_for_unknown_track_is_noop():
    s = StatsAggregator(GROUPS)
    a = TrackAgeAggregator(0.0, 1, 10, GROUPS)
    a.add(40, 1, 0)
    s.set_age(99, a.estimate())
    assert s.snapshot()["age_confirmed"] == 0
