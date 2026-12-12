"""Split curated features by participant into train, validation, test and a monitoring baseline.

Expected input: Parquet or CSV files with a participant_id column, a dropped_out label (0/1) and
numeric features such as wear_hours_7d, sync_gap_days_max, missed_epro_14d, days_in_study.
Output: CSV without header, label first (the format the built-in XGBoost algorithm expects).
"""
from pathlib import Path

import numpy as np
import pandas as pd

BASE = Path("/opt/ml/processing")
LABEL, GROUP = "dropped_out", "participant_id"


def read_all(folder: Path) -> pd.DataFrame:
    frames = [pd.read_parquet(f) for f in folder.rglob("*.parquet")]
    frames += [pd.read_csv(f) for f in folder.rglob("*.csv")]
    if not frames:
        raise SystemExit(f"no input files under {folder}")
    return pd.concat(frames, ignore_index=True)


def main() -> None:
    df = read_all(BASE / "input").dropna(subset=[LABEL])
    features = sorted(c for c in df.columns if c not in (LABEL, GROUP))

    rng = np.random.default_rng(42)
    participants = df[GROUP].unique()
    rng.shuffle(participants)
    n = len(participants)
    split = {
        "train": participants[: int(n * 0.7)],
        "validation": participants[int(n * 0.7): int(n * 0.85)],
        "test": participants[int(n * 0.85):],
    }
    for name, ids in split.items():
        part = df[df[GROUP].isin(ids)]
        out = BASE / name
        out.mkdir(parents=True, exist_ok=True)
        part[[LABEL, *features]].to_csv(out / f"{name}.csv", header=False, index=False)
        if name == "train":
            # Baseline = what the endpoint will receive: features only, same order, no label
            (BASE / "baseline").mkdir(parents=True, exist_ok=True)
            part[features].to_csv(BASE / "baseline" / "baseline.csv", header=False, index=False)

    print(f"{n} participants, features: {features}")


if __name__ == "__main__":
    main()
