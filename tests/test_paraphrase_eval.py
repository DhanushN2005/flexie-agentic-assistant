"""The paraphrase eval must never show the router confidently wrong on loose wording (the agent is never asked then)."""
from evals.paraphrase_run import main


def test_no_confident_wrong_routes_on_paraphrases(capsys):
    assert main(["--max-wrong-confident", "0.0"]) == 0
    assert "wrong_confident=0.0%" in capsys.readouterr().out
