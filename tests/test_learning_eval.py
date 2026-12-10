def test_learning_eval_cases_are_wrong_before_and_right_after():
    from evals import learning_eval
    from evals.learning_eval import CASES
    n = sum(1 for line in CASES.read_text(encoding="utf-8").splitlines() if line.strip())
    assert n >= 30
    assert learning_eval.run() == 0
