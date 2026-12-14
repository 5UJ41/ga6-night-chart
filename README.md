# GA6 night chart agent

An unattended agent that waits for the GA6 "The chart without a CSV" question to open,
reads the chart, and publishes report.json.

- agent.py: polls the GA6 page every 30 s with Playwright (headless Chromium, saved session).
- When the chart opens it hovers over the chart to collect tooltip values, takes a screenshot,
  and asks a vision LLM (via AI Pipe) to return {"assignment": ..., "values": {"D01": ...}}.
- It validates the result (integers, no missing dates), commits report.json and extract.txt
  to this repo, and submits the commit permalink on the page.
- extract.txt is a copy of agent.py, the reproducible extraction script.