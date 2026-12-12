"""Weekly sensor quality report: participants whose devices are not producing usable data.

Flags participants with under 8 hours of wear per day or a sync gap over 3 days in the last week,
so site staff can follow up before the data gap affects the study (and the dropout model).
"""
import argparse
import json
from pathlib import Path

import pandas as pd

BASE = Path("/opt/ml/processing")
MIN_WEAR_HOURS_PER_DAY, MAX_SYNC_GAP_DAYS = 8, 3


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--release", required=True)
    args = p.parse_args()

    files = [*(BASE / "input").rglob("*.parquet")]
    events = pd.concat([pd.read_parquet(f) for f in files], ignore_index=True)
    events["timestamp"] = pd.to_datetime(events["timestamp"], utc=True)
    now = events["timestamp"].max()
    week = events[events["timestamp"] > now - pd.Timedelta(days=7)]

    wear = week[week["event_type"] == "wear_minutes"].groupby("participant_id")["value"].sum() / 60 / 7
    last_sync = events[events["event_type"] == "sync"].groupby("participant_id")["timestamp"].max()
    gap = (now - last_sync).dt.total_seconds() / 86400

    report = pd.DataFrame({"wear_hours_per_day": wear, "days_since_sync": gap}).fillna(
        {"wear_hours_per_day": 0, "days_since_sync": 99})
    report["flag_low_wear"] = report["wear_hours_per_day"] < MIN_WEAR_HOURS_PER_DAY
    report["flag_sync_gap"] = report["days_since_sync"] > MAX_SYNC_GAP_DAYS
    flagged = report[report["flag_low_wear"] | report["flag_sync_gap"]]

    out = BASE / "report"
    out.mkdir(parents=True, exist_ok=True)
    flagged.reset_index().to_csv(out / "flagged_participants.csv", index=False)
    (out / "summary.json").write_text(json.dumps({
        "release": args.release,
        "participants": int(len(report)),
        "flagged": int(len(flagged)),
        "as_of": now.isoformat(),
    }, indent=2))
    print(f"{len(flagged)} of {len(report)} participants flagged")


if __name__ == "__main__":
    main()
