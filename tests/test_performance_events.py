import json

import pytest

from platform_core.performance import Operation, measure


def test_performance_event_is_bounded_and_redacted(capsys):
    with pytest.raises(ValueError):
        with measure(Operation.SUGGEST) as sample:
            sample.items = 3
            raise ValueError("private search")
    event = json.loads(capsys.readouterr().out)
    assert event.pop("duration_ms") >= 0
    assert event == {"event": "platform.performance.v1", "operation": "dictionary.suggest",
                     "failed": True, "items": 3, "response_bytes": 0}
