# pattern: silent_nan_guard
import pytest
from test_v2_memory import predictions, write_run

from expkit.v1_guards import GuardError
from expkit.v2_memory import inspect_errors


def test_nonfinite_predictions_fail_closed():
    rows = predictions()
    rows[72]["y_pred"] = float("nan")
    write_run(rows=rows)
    with pytest.raises(GuardError, match="MALFORMED_PREDS"):
        inspect_errors("p", "a")
