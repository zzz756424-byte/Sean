"""Check whether LINE already accepted today's StockSeeker summary."""

import datetime as dt
import os
from zoneinfo import ZoneInfo

from flightseeker_schedule import api


def prior_delivery(actions, branch, current_run, day):
    midnight = day.astimezone(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    runs = api(f"{actions}/workflows/StockSeeker.yml/runs", branch=branch,
               created=f">={midnight}", per_page=100)["workflow_runs"]
    for run in runs:
        if run["id"] == current_run or run["status"] != "completed":
            continue
        jobs = api(f"{actions}/runs/{run['id']}/jobs", filter="all")["jobs"]
        if any(step["name"] == "Send stock summary to LINE" and step["conclusion"] == "success"
               for job in jobs for step in job.get("steps", [])):
            return run["id"]
    return None


def main():
    now = dt.datetime.now(ZoneInfo("Asia/Taipei"))
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if now.weekday() >= 5 or not dt.time(8, 15) <= now.time() < dt.time(9, 5):
        print("Outside the morning delivery window. Skipping delayed schedule.")
    else:
        actions = f"repos/{os.environ['GITHUB_REPOSITORY']}/actions"
        prior = prior_delivery(actions, os.environ["STOCK_BRANCH"], int(os.environ["GITHUB_RUN_ID"]), midnight)
        if prior is None:
            print("No successful LINE delivery found today. Building the summary.")
            return
        print(f"LINE delivery already succeeded in run {prior}.")
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        output.write("skip=true\n")


if __name__ == "__main__":
    main()
