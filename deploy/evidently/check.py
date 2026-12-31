"""Has the data people send changed? /then/data.csv is what the model learned from, /now/inputs.csv what the app received."""
import json
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")

import pandas  # noqa: E402
from evidently import Report  # noqa: E402
from evidently.metrics import ValueDrift  # noqa: E402

ENOUGH = 30
NEWEST = 1000


def check(then: pandas.DataFrame, now: pandas.DataFrame) -> dict:
    """``then`` has the answer in its last column, which nobody sends."""
    columns = [name for name in then.columns[:-1] if name in now.columns and pandas.api.types.is_numeric_dtype(then[name])]
    if not columns:
        return {"error": "The saved numbers do not have the same column names as the training data."}
    now = now[columns].apply(pandas.to_numeric, errors="coerce").dropna().tail(NEWEST)
    if len(now) < ENOUGH:
        return {"rows": len(now), "enough": ENOUGH, "columns": []}
    # Shared between the columns, so checking many of them does not raise false alarms.
    limit = 0.01 / len(columns)
    result = Report([ValueDrift(column=name, method="ks", threshold=limit) for name in columns]).run(now, then[columns])
    chances = [float(item["value"]) for item in result.dict()["metrics"]]
    return {"rows": len(now), "enough": ENOUGH, "columns": [
        {"name": name, "changed": chance < limit, "then": round(float(then[name].mean()), 4), "now": round(float(now[name].mean()), 4)}
        for name, chance in zip(columns, chances, strict=True)]}


if __name__ == "__main__":
    saved = Path("/now/inputs.csv")
    try:
        found = check(pandas.read_csv("/then/data.csv"), pandas.read_csv(saved, on_bad_lines="skip")) if saved.is_file() \
            else {"error": "missing"}
    except (ValueError, pandas.errors.ParserError):
        found = {"error": "The saved numbers could not be read."}
    print(json.dumps(found))
