"""Evaluate the trained model on held-out participants and write evaluation.json."""
import json
import pickle
import tarfile
from pathlib import Path

import numpy as np
import pandas as pd
import xgboost as xgb
from sklearn.metrics import average_precision_score, roc_auc_score

BASE = Path("/opt/ml/processing")


def load_booster() -> xgb.Booster:
    with tarfile.open(BASE / "model" / "model.tar.gz") as tar:
        tar.extractall(BASE / "model")
    path = BASE / "model" / "xgboost-model"
    booster = xgb.Booster()
    try:
        booster.load_model(str(path))
    except xgb.core.XGBoostError:
        booster = pickle.loads(path.read_bytes())   # older containers pickle the booster
    return booster


def main() -> None:
    test = pd.read_csv(BASE / "test" / "test.csv", header=None)
    y, X = test.iloc[:, 0].to_numpy(), test.iloc[:, 1:].to_numpy()
    scores = load_booster().predict(xgb.DMatrix(X))

    top = np.argsort(-scores)[: max(1, len(scores) // 10)]
    report = {
        "metrics": {
            "auc": {"value": float(roc_auc_score(y, scores))},
            "average_precision": {"value": float(average_precision_score(y, scores))},
            # Of the 10% flagged as highest risk, how many actually dropped out
            "precision_at_top_decile": {"value": float(y[top].mean())},
            "test_participant_rows": {"value": int(len(y))},
        }
    }
    out = BASE / "evaluation"
    out.mkdir(parents=True, exist_ok=True)
    (out / "evaluation.json").write_text(json.dumps(report, indent=2))
    print(json.dumps(report))


if __name__ == "__main__":
    main()
