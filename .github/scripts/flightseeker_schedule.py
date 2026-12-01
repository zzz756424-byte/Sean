"""Skip a scheduled search when another run already searched this time slot."""

import datetime as dt
import json
import os
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo


def slot_bounds(created_at, cron):
    taipei = ZoneInfo("Asia/Taipei")
    created = dt.datetime.fromisoformat(created_at).astimezone(taipei)
    minute, hours, *_ = cron.split()
    hours = [int(hour) for hour in hours.split(",")]
    triggers = [date.replace(hour=hour, minute=int(minute), second=0, microsecond=0)
                for date in (created - dt.timedelta(days=1), created) for hour in hours]
    start = max(trigger for trigger in triggers if trigger <= created).replace(minute=10)
    next_hour = next((hour for hour in hours if hour > start.hour), None)
    end = (start + dt.timedelta(days=1)).replace(hour=hours[0]) if next_hour is None else start.replace(hour=next_hour)
    return start, end


def api(path, **params):
    base = os.environ["GITHUB_API_URL"]
    request = Request(f"{base}/{path}?{urlencode(params)}", headers={
        "Authorization": f"Bearer {os.environ['GH_TOKEN']}",
        "Accept": "application/vnd.github+json",
    })
    with urlopen(request, timeout=15) as response:
        return json.load(response)


def existing_search(actions, current, start, end):
    start_utc = start.astimezone(dt.UTC).isoformat().replace("+00:00", "Z")
    path = f"{actions}/workflows/FlightSeeker.yml/runs"
    for run in api(path, event="schedule", branch=current["head_branch"],
                   created=f">={start_utc}", per_page=100)["workflow_runs"]:
        if run["id"] == current["id"] or dt.datetime.fromisoformat(run["created_at"]) >= end:
            continue
        jobs = api(f"{actions}/runs/{run['id']}/jobs", filter="all")["jobs"]
        for job in jobs:
            for step in job.get("steps", []):
                if step["name"] == "Search flights" and step["conclusion"] in {"success", "failure"}:
                    return run["id"]
    return None


def main():
    actions = f"repos/{os.environ['GITHUB_REPOSITORY']}/actions"
    current = api(f"{actions}/runs/{os.environ['GITHUB_RUN_ID']}")
    start, end = slot_bounds(current["created_at"], os.environ["FLIGHTSEEKER_CRON"])
    prior = existing_search(actions, current, start, end)
    if prior is None:
        print(f"No search recorded for {start:%Y-%m-%d %H:%M %Z}. Running flight search.")
    else:
        print(f"Search already ran for {start:%Y-%m-%d %H:%M %Z} in run {prior}.")
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
            output.write("skip=true\n")


if __name__ == "__main__":
    main()
