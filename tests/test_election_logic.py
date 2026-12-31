from services.election_logic import tally_election_votes

def test_standard_election_winners():
    candidates = [101, 102, 103]
    ballots = [101, 101, 101, 102, 102, 103]
    winners, ranking, tie_logs = tally_election_votes(candidates, ballots, elector_number=2)
    assert winners == [101, 102]
    assert ranking[0] == (101, 3)
    assert tie_logs == []

def test_tie_breaking_lottery():
    candidates = [101, 102, 103]
    # 三人皆得 2 票，爭奪 2 個名額，必觸發平票抽籤
    ballots = [101, 101, 102, 102, 103, 103]
    winners, ranking, tie_logs = tally_election_votes(candidates, ballots, elector_number=2)
    assert len(winners) == 2
    assert set(winners).issubset({101, 102, 103})
    assert len(tie_logs) == 1

def test_zero_votes_candidates_included():
    candidates = [101, 102]
    ballots = []
    winners, ranking, _ = tally_election_votes(candidates, ballots, elector_number=1)
    assert len(winners) == 1
    assert len(ranking) == 2
