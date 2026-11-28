"""Threshold sweeps replay recorded runs without re-running the pipeline."""

from contextly.evaluation.calibration import choose, operating_point, sweep


def _item(answerable: bool, score: float, refused: bool = False, hit: bool = True) -> dict:
    return {
        "answerable": answerable,
        "refused": refused,
        "retrieved": [{"score": 0.1, "rerank_score": score}],
        "retrieval": {"hit": 1.0 if hit else 0.0},
    }


ITEMS = [_item(True, 0.9), _item(True, 0.7), _item(True, 0.2, hit=False), _item(False, 0.3), _item(False, 0.1)]


def test_operating_point_counts_score_based_refusals():
    point = operating_point(ITEMS, 0.5)
    assert point.refusal_accuracy == 1.0
    assert point.false_refusal_rate == round(1 / 3, 4)
    assert point.answered_with_evidence == 1.0


def test_zero_threshold_answers_everything():
    point = operating_point(ITEMS, 0.0)
    assert point.refusal_accuracy == 0.0
    assert point.false_refusal_rate == 0.0


def test_choose_picks_the_best_balanced_accuracy():
    best = choose(sweep(ITEMS))
    assert 0.3 <= best.threshold <= 0.7
    assert best.refusal_accuracy == 1.0
