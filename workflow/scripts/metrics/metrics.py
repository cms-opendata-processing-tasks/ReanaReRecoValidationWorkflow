"""Time and output size of each cmsRun pass, from results/metrics/:
<pass>_<job>.tsv (time), .size (output bytes) and .tier ("<input> <output>"
data formats, run_step.sh).

Writes metrics.csv/.md (per pass) and the per-job details. Rows are the passes
that ran, labelled by their data formats: "RAW → RECO (prompt)" in the .md
files; the .csv files keep the pass name as index, with a "Data formats" column.
"""
import os
import sys
from collections import Counter

import pandas as pd

metrics_path = sys.argv[1]

# Chain order; a pass's peak storage includes the output of the pass before it.
STEP_ORDER = ["prompt", "reco", "pat", "nano"]

times = {}    # pass -> {job: seconds}
sizes = {}    # pass -> {job: bytes}
formats = {}  # pass -> Counter of "<input> → <output>"

for filename in os.listdir(metrics_path):
    name, ext = os.path.splitext(filename)
    if ext not in (".tsv", ".size", ".tier") or "_" not in name:
        continue
    step, job = name.rsplit("_", 1)
    if not job.isdigit():
        continue
    with open(os.path.join(metrics_path, filename)) as f:
        metric = f.readline().strip()
    if not metric:
        continue
    if ext == ".tsv":
        times.setdefault(step, {})[int(job)] = float(metric.split("\t")[0])
    elif ext == ".size":
        sizes.setdefault(step, {})[int(job)] = int(metric)
    else:
        formats.setdefault(step, Counter())[" → ".join(metric.split(" ", 1))] += 1

# The passes that ran, in chain order (any unknown pass last).
ran = [s for s in STEP_ORDER if s in times or s in sizes]
ran += sorted((set(times) | set(sizes)) - set(ran))


def format_label(step):
    """"RAW → RECO", or each seen combination when jobs differ."""
    seen = formats.get(step)
    return " / ".join(f for f, _ in seen.most_common()) if seen else "?"


def display(step):
    return "%s (%s)" % (format_label(step), step)


summary = {}
prev_bytes = 0
for step in ran:
    total = sum(sizes.get(step, {}).values())
    row = {
        "Data formats": format_label(step),
        "Total Size (Bytes)": total,
        "Total Size (GBs)": total / (1024**3),
        "File Count": len(sizes.get(step, {})),
        # The pass's output and its input, the previous pass's output.
        "Peak Storage (GBs)": (total + prev_bytes) / (1024**3),
    }
    t = list(times.get(step, {}).values())
    if t:
        row["Avg Time (s)"] = sum(t) / len(t)
        row["Avg Time (h)"] = row["Avg Time (s)"] / 3600
    summary[step] = row
    prev_bytes = total

summary_df = pd.DataFrame.from_dict(summary, orient="index")
jobs = sorted(set(j for d in list(times.values()) + list(sizes.values()) for j in d))
time_details_df = pd.DataFrame({j: {s: times.get(s, {}).get(j) for s in ran} for j in jobs}).reindex(ran)
storage_details_df = pd.DataFrame({j: {s: sizes.get(s, {}).get(j) for s in ran} for j in jobs}).reindex(ran)


def write(df, csv_name, md_name):
    df.to_csv(os.path.join("results/metrics", csv_name))
    labelled = df.drop(columns=["Data formats"], errors="ignore").rename(index=display)
    with open(os.path.join("results/metrics", md_name), "w") as f:
        f.write(labelled.to_markdown())


write(summary_df, "metrics.csv", "metrics.md")
write(time_details_df, "time_step_details_seconds.csv", "time_details_seconds.md")
write(storage_details_df, "storage_step_details_bytes.csv", "storage_step_details_bytes.md")
