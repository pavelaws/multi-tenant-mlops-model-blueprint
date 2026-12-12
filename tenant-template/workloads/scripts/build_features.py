"""Daily dropout features per participant from raw device and app data.

Input: Parquet or CSV events with participant_id, timestamp, event_type
(wear_minutes, sync, epro_due, epro_done) and value. Output: one row per participant with the
features the dropout model trains on, in the same column order as in dev.
"""
import argparse
from pathlib import Path

import pandas as pd

BASE = Path("/opt/ml/processing")


def read_all(folder: Path) -> pd.DataFrame:
    frames = [pd.read_parquet(f) for f in folder.rglob("*.parquet")]
    frames += [pd.read_csv(f) for f in folder.rglob("*.csv")]
    if not frames:
        raise SystemExit(f"no input files under {folder}")
    return pd.concat(frames, ignore_index=True)


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--release", required=True)
    args = p.parse_args()

    events = read_all(BASE / "input")
    events["timestamp"] = pd.to_datetime(events["timestamp"], utc=True)
    now = events["timestamp"].max()
    last_7d = events[events["timestamp"] > now - pd.Timedelta(days=7)]
    last_14d = events[events["timestamp"] > now - pd.Timedelta(days=14)]

    wear = last_7d[last_7d["event_type"] == "wear_minutes"].groupby("participant_id")["value"].sum() / 60
    syncs = events[events["event_type"] == "sync"].sort_values("timestamp")
    sync_gap = syncs.groupby("participant_id")["timestamp"].apply(
        lambda s: s.diff().max().total_seconds() / 86400 if len(s) > 1 else 0.0)
    due = last_14d[last_14d["event_type"] == "epro_due"].groupby("participant_id").size()
    done = last_14d[last_14d["event_type"] == "epro_done"].groupby("participant_id").size()
    first_seen = events.groupby("participant_id")["timestamp"].min()

    features = pd.DataFrame({
        "days_in_study": (now - first_seen).dt.days,
        "missed_epro_14d": due.sub(done, fill_value=0).clip(lower=0),
        "sync_gap_days_max": sync_gap,
        "wear_hours_7d": wear,
    }).fillna(0).reset_index()
    features["feature_release"] = args.release   # which code produced these rows

    out = BASE / "features"
    out.mkdir(parents=True, exist_ok=True)
    features.to_parquet(out / "features.parquet", index=False)
    print(f"{len(features)} participants, release {args.release}")


if __name__ == "__main__":
    main()
