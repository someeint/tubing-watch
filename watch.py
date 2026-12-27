"""Watch Summit at Snoqualmie tubing dates and send an ntfy alert when one opens.

python watch.py test   one check, prints open dates, sends a test alert if NTFY_TOPIC is set
python watch.py watch  checks every 15 minutes until the run's time is up
"""
import datetime as dt
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo

from playwright.sync_api import sync_playwright

URL = "https://shop.summitatsnoqualmie.com/l/tubing/p/tubingtickets"
STATE = Path("state.json")
MONTHS = 3
EVERY = 15 * 60
RUN_FOR = 5.5 * 3600
ALERT_AFTER_FAILURES = 4  # about an hour

READ_CELLS = """() => {
  const cells = [...document.querySelectorAll('.air-datepicker-cell.-day-:not(.-other-month-)')];
  return {
    loaded: cells.some(c => !c.classList.contains('-disabled-') || c.classList.contains('noinventory')),
    open: cells.filter(c => !c.classList.contains('-disabled-'))
               .map(c => [+c.dataset.year, +c.dataset.month + 1, +c.dataset.date]),
  };
}"""


def today():
    return dt.datetime.now(ZoneInfo("America/Los_Angeles")).date()


def get_open_dates():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            page = browser.new_page()
            page.goto(URL, wait_until="domcontentloaded", timeout=60000)
            try:
                page.wait_for_selector(".air-datepicker-cell.-day-", timeout=60000)
            except Exception:
                raise RuntimeError(f"calendar did not load (page title: {page.title()!r})")
            found, any_loaded = set(), False
            title = page.locator(".air-datepicker-nav--title").first
            for month in range(MONTHS):
                if month:
                    before = title.inner_text()
                    page.locator('.air-datepicker-nav--action[data-action="next"]').first.click()
                    for _ in range(20):
                        if title.inner_text() != before:
                            break
                        page.wait_for_timeout(250)
                    else:
                        raise RuntimeError("calendar did not move to the next month")
                # Availability arrives after the calendar is drawn: wait for a steady reading.
                previous = None
                for _ in range(10):
                    page.wait_for_timeout(1500)
                    data = page.evaluate(READ_CELLS)
                    if data["loaded"] and data == previous:
                        break
                    previous = data
                any_loaded |= data["loaded"]
                found |= {dt.date(*d) for d in data["open"]}
            if not any_loaded:
                raise RuntimeError("calendar loaded without availability")
            return sorted(d for d in found if d >= today())
        finally:
            browser.close()


def pretty(dates):
    return ", ".join(f"{d:%a %b} {d.day}" for d in dates)


def notify(title, body, priority="default"):
    request = urllib.request.Request(
        "https://ntfy.sh/" + os.environ["NTFY_TOPIC"].strip(),
        data=body.encode(),
        headers={"Title": title, "Priority": priority, "Tags": "snowflake", "Click": URL},
    )
    urllib.request.urlopen(request, timeout=30).close()


def save(dates):
    STATE.write_text(json.dumps([d.isoformat() for d in dates], indent=1) + "\n")
    subprocess.run(["git", "add", str(STATE)], check=True)
    if subprocess.run(["git", "diff", "--cached", "--quiet"]).returncode:
        subprocess.run(["git", "commit", "-qm", "Update open dates"], check=True)
        subprocess.run(["git", "pull", "-q", "--rebase"], check=True)
        subprocess.run(["git", "push", "-q"], check=True)


def check():
    dates = get_open_dates()
    print(f"{dt.datetime.now(ZoneInfo('America/Los_Angeles')):%b %d %H:%M} open: {pretty(dates)}", flush=True)
    if STATE.exists():
        known = {dt.date.fromisoformat(d) for d in json.loads(STATE.read_text())}
        # A month seen for the first time is not news.
        months = {(d.year, d.month) for d in known} | {(today().year, today().month)}
        new = [d for d in dates if d not in known and (d.year, d.month) in months]
        if new:
            notify("Tubing tickets opened", f"New: {pretty(new)}", "high")
    save(dates)


def watch():
    end, failures = time.monotonic() + RUN_FOR, 0
    while True:
        started = time.monotonic()
        try:
            check()
            failures = 0
        except Exception as error:
            failures += 1
            print(f"check failed ({failures}): {type(error).__name__}: {error}", flush=True)
            if failures == ALERT_AFTER_FAILURES:
                try:
                    notify("Tubing watch is having trouble", "It has not been able to read the ticket page for about an hour.")
                except Exception as notify_error:
                    print(f"could not notify: {type(notify_error).__name__}", flush=True)
        next_start = started + EVERY
        if next_start > end:
            return
        time.sleep(max(0, next_start - time.monotonic()))


def test():
    dates = get_open_dates()
    print("Open dates:", pretty(dates) or "none")
    if os.environ.get("NTFY_TOPIC"):
        notify("Tubing watch test", f"It works. Open now: {pretty(dates) or 'none'}")
        print("Test alert sent.")
    else:
        print("NTFY_TOPIC is not set, so no test alert was sent.")


if __name__ == "__main__":
    if sys.argv[1:] == ["test"]:
        test()
    elif not os.environ.get("NTFY_TOPIC"):
        print("NTFY_TOPIC is not set yet, so there is nothing to do.")
    else:
        watch()
