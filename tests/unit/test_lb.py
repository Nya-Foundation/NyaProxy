"""LoadBalancer: one test per selection strategy, plus its bookkeeping."""

from nya.services.lb import RESPONSE_TIME_WINDOW, LoadBalancer


def test_round_robin_cycles_through_keys_in_order():
    lb = LoadBalancer(["a", "b", "c"])
    assert [lb.next() for _ in range(6)] == ["a", "b", "c", "a", "b", "c"]


def test_random_returns_known_keys():
    lb = LoadBalancer(["a", "b", "c"], "random")
    assert {lb.next() for _ in range(50)} <= {"a", "b", "c"}


def test_least_requests_picks_the_least_used_key():
    lb = LoadBalancer(["a", "b", "c"], "least_requests")
    lb.update_request_count("a", 5)
    lb.update_request_count("b", 2)
    lb.update_request_count("ghost", 10)

    assert lb.next() == "c"
    assert "ghost" not in lb.requests_count


def test_fastest_response_picks_the_lowest_average_latency():
    lb = LoadBalancer(["a", "b"], "fastest_response")
    lb.record_response_time("a", 1.0)
    assert lb.next() == "b"  # no history yet, so it is tried first

    lb.record_response_time("b", 3.0)
    assert lb.next() == "a"


def test_response_time_history_is_bounded():
    lb = LoadBalancer(["a"], "fastest_response")
    for i in range(RESPONSE_TIME_WINDOW + 50):
        lb.record_response_time("a", float(i))
    lb.record_response_time("ghost", 1.0)

    assert len(lb.response_times["a"]) == RESPONSE_TIME_WINDOW
    assert "ghost" not in lb.response_times


def test_weighted_never_picks_a_zero_weight_key():
    lb = LoadBalancer(["a", "b"], "weighted", [1, 0])
    assert {lb.next() for _ in range(50)} == {"a"}


def test_weights_are_padded_and_truncated_to_the_keys():
    assert LoadBalancer(["a", "b", "c"], "weighted", [5]).weights == [5, 1, 1]
    assert LoadBalancer(["a", "b"], "weighted", [1, 2, 3]).weights == [1, 2]
    assert LoadBalancer(["a", "b"], "weighted", [0, 0]).next() in {"a", "b"}


def test_an_empty_pool_still_yields_a_blank_key():
    assert LoadBalancer([]).next() == ""
