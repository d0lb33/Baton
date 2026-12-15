"""Summarize redacted Hx draft checks without printing IDs, tokens or mail."""
import argparse
from collections import defaultdict
import json
from pathlib import Path


def summarize(rows):
    """Link each marked draft to acknowledgement and subsequent readback."""
    requests = {}
    marked = []
    fields = defaultdict(list)
    responses = {}
    for row in rows:
        event, number = row.get("event"), row.get("number")
        if event == "request":
            requests[number] = row
            if row.get("root") == "2.6" and row.get("matches"):
                marked.append(number)
        elif event in ("response", "sync_end"):
            responses[number] = row
        for field in row.get("fields", []):
            if field["type"] == 195 and field["size"] > 0:
                fields[field["ref"]].append((number, event, field))
    groups = {}
    for number in marked:
        req = requests[number]
        rsp = responses.get(number, {})
        # Only claim an identity match when both sides have the same alias.
        item = next((f["ref"] for f in req.get("fields", [])
                     if f["tags"] == "2.6/2.11/21.27" and f["size"] and f["type"] == 195), None)
        if item:
            groups.setdefault(item, len(groups) + 1)
        ack = []
        readback = []
        first_reply = None
        for n, direction, field in fields.get(item, []):
            if direction != "response":
                continue
            if field["tags"] in ("2.6/21.45", "2.6/21.33"):
                if first_reply is None and n <= number and responses[n].get("status") == 200:
                    first_reply = n
                if n == number:
                    ack.append(field["tags"])
            if n <= number or field["tags"] not in (
                    "13.31/18.56/13.34/21.27", "13.32/13.34/21.27", "9.56/0.49/21.27",
                    "32.36/32.38/32.39/20.54/13.34/21.27"):
                continue
            # Do not credit a marker found in another record in the same batch.
            matches = {location["marker"] for location in responses[n].get("locations", [])
                       if location["tags"].rsplit("/", 1)[0] == field["tags"].rsplit("/", 1)[0]
                       and location["index"][:-1] == field["index"][:-1]}
            if responses[n].get("status") == 200 and matches and set(req["matches"]) <= matches:
                readback.append(n)
        yield {"request": number, "markers": req["matches"], "item_group": groups.get(item),
               "first_id_reply": first_reply,
               "http": rsp.get("status"), "matching_reply_fields": ack,
               "matching_readbacks": sorted(set(readback))}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("report", type=Path)
    args = parser.parse_args()
    with args.report.open() as log:
        for row in summarize(json.loads(line) for line in log):
            print(json.dumps(row))
