import json
import os
import sys

import awkward as ak
import numpy as np
import pandas as pd
import uproot
from scipy.stats import wilcoxon

# Usage: Event_comparison.py <our nano_merged.root> <reference_matched.root> <branch_comparison.csv> <summary.txt>
#            [<processed_events.json>]
#
# Our RAW input is byte-identical to the official one (same adler32 in DBS)
# and every step reruns the official release + global tag + configuration,
# so the expected result is bit-for-bit identical NanoAOD. Events are paired
# on (run, event) and EVERY branch present in both files is compared value
# by value, then classified as:
#
#   IDENTICAL  - every value bit-for-bit equal
#   PRECISION  - differences no larger than one unit in the last place NanoAOD
#                stores (NanoAOD truncates float mantissas, so ~1e-6 level
#                numerical noise, e.g. from ML inference or CPU differences,
#                can flip that last stored bit)
#   DIFFERENT  - anything else, incl. differing object multiplicities
#
# PASS needs every event in both files: the reference holds the events we wrote
# and those our jobs read or should have read (processed_events.py), so an
# unmatched event is one the reference doesn't have or one we lost.
#
# A collection we fill whose product isn't in the reference files is
# NOT_IN_REFERENCE: the reference tier doesn't store it (our RECO output
# compared with an AOD reference: e.g. ZDC rechits), so it can't be compared;
# listed, not a failure. aod_dump.py's "Stored" tree says which products the
# files have; one that is there but empty is compared. NanoAOD has no such
# tree: a collection with branches is stored.
#
# A reference-only boolean branch that is False in every matched event is
# ZERO_FILLED_IN_REFERENCE (a trigger path of another run's menu, filled in
# by haddnano when the official files were merged), not a failure.
#
# A distribution-level test (e.g. two-sample chi2) is not used: it assumes
# independent samples, whereas these are the same collisions.
merged_nano = sys.argv[1]
reference_root = sys.argv[2]
branch_report = sys.argv[3]
summary_file = sys.argv[4]
processed = json.load(open(sys.argv[5])) if len(sys.argv) > 5 else None

ID_BRANCHES = ["run", "luminosityBlock", "event"]
MIN_VALUES_FOR_WILCOXON = 10
# The matched events where any branch differs, with the branches, are written
# next to the summary, so a failure can be traced to its events (and job).
differing_events_file = os.path.join(os.path.dirname(os.path.abspath(summary_file)), "differing_events.csv")
unmatched_events_file = os.path.join(os.path.dirname(os.path.abspath(summary_file)), "unmatched_events.csv")


def load(path):
    with uproot.open(path) as f:
        return f["Events"].arrays()


def not_stored(path):
    """The collections aod_dump.py found no product for in the file's inputs."""
    with uproot.open(path) as f:
        if "Stored" not in f:
            return set()
        return set(name for name, flag in f["Stored"].arrays(library="np").items() if not flag[0])


def event_key(arrays):
    return (ak.to_numpy(arrays["run"]).astype(np.uint64) * np.uint64(1 << 40)
            + ak.to_numpy(arrays["event"]).astype(np.uint64))


def stored_mantissa_bits(*values):
    """Number of float32 mantissa bits NanoAOD actually kept for this branch,
    inferred from the most precise value seen."""
    bits = 0
    for v in values:
        m = v.astype(np.float32).view(np.uint32) & np.uint32(0x7FFFFF)
        m = m[m != 0]
        if len(m):
            lowest_set_bit = m & (~m + np.uint32(1))
            bits = max(bits, int(23 - np.log2(lowest_set_bit).astype(int).min()))
    return bits if bits else 23


def event_differs(a, b):
    """Per matched event: True where the branch's values (or, for a
    collection, its object count) differ. NaN equals NaN."""
    if a.ndim > 1:
        same_len = ak.num(a) == ak.num(b)
        a_s = a[same_len]
        b_s = b[same_len]
        eq = a_s == b_s
        if np.issubdtype(np.asarray(ak.flatten(a_s)).dtype, np.floating):
            eq = eq | (np.isnan(a_s) & np.isnan(b_s))
        differs = np.ones(len(a), dtype=bool)
        differs[ak.to_numpy(same_len)] = ak.to_numpy(~ak.all(eq, axis=1))
        return differs
    a_n, b_n = ak.to_numpy(a), ak.to_numpy(b)
    eq = a_n == b_n
    if np.issubdtype(a_n.dtype, np.floating):
        eq |= np.isnan(a_n) & np.isnan(b_n)
    return ~eq


def compare_values(a, b):
    """Compare two equal-length flat arrays; returns a dict of statistics."""
    is_float = np.issubdtype(a.dtype, np.floating)
    a64 = a.astype(np.float64)
    b64 = b.astype(np.float64)
    equal = (a == b)
    if is_float:
        equal |= np.isnan(a64) & np.isnan(b64)

    stats = {
        "n_values": len(a),
        "n_differing": int((~equal).sum()),
        "frac_identical": equal.mean() if len(a) else np.nan,
        "frac_within_precision": np.nan,
        "precision_bits": np.nan,
        "max_abs_diff": np.nan,
        "mean_diff": np.nan,
        "rms_diff": np.nan,
        "wilcoxon_p": np.nan,
    }
    if not len(a):
        return stats

    finite = np.isfinite(a64) & np.isfinite(b64)
    diff = a64[finite] - b64[finite]
    if len(diff):
        stats["max_abs_diff"] = np.abs(diff).max()

    if is_float:
        bits = stored_mantissa_bits(a[finite], b[finite])
        magnitude = np.maximum(np.abs(a64), np.abs(b64))
        with np.errstate(divide="ignore"):
            one_unit = np.where(magnitude > 0, 2.0 ** (np.floor(np.log2(magnitude)) - bits), 0.0)
        within = equal | (finite & (np.abs(a64 - b64) <= one_unit * (1 + 1e-9)))
        stats["frac_within_precision"] = within.mean()
        stats["precision_bits"] = bits
        # Paired residuals (ours - reference) over the same objects: a
        # systematic shift shows up as a non-zero mean / small Wilcoxon p.
        if len(diff):
            stats["mean_diff"] = diff.mean()
            stats["rms_diff"] = np.sqrt(np.mean(diff ** 2))
            nonzero = diff[diff != 0]
            if len(nonzero) >= MIN_VALUES_FOR_WILCOXON:
                stats["wilcoxon_p"] = wilcoxon(nonzero).pvalue
    return stats


ours = load(merged_nano)
ref = load(reference_root)

our_keys, ref_keys = event_key(ours), event_key(ref)
_, i_ours, i_ref = np.intersect1d(our_keys, ref_keys, return_indices=True)
only_ours = ~np.isin(our_keys, ref_keys)
only_ref = ~np.isin(ref_keys, our_keys)
n_only_ours, n_only_ref = int(only_ours.sum()), int(only_ref.sum())
n_repeated = len(our_keys) - len(np.unique(our_keys))
n_repeated_ref = len(ref_keys) - len(np.unique(ref_keys))
ours_m = ours[i_ours]
ref_m = ref[i_ref]

our_branches = set(ours.fields)
ref_branches = set(ref.fields)
common = sorted(our_branches & ref_branches)

# Collections we fill and the reference files don't store: their branches are
# reported, not compared.
not_in_reference = set()
for coll in not_stored(reference_root):
    if "n" + coll in common and ak.to_numpy(ours_m["n" + coll]).any():
        not_in_reference |= set(b for b in common if b == "n" + coll or b.startswith(coll + "_"))

rows = []
differing = {}   # matched-event index -> branches that differ there
for branch in common:
    if branch in not_in_reference:
        rows.append({"branch": branch, "status": "NOT_IN_REFERENCE", "n_events": len(ours_m[branch])})
        continue
    a = ours_m[branch]
    b = ref_m[branch]
    if a.ndim > 1:
        # Jagged collection: values are compared object by object (in their
        # stored, pt-ordered position) in events where the multiplicity agrees.
        same_len = ak.to_numpy(ak.num(a) == ak.num(b))
        n_multiplicity_mismatch = int((~same_len).sum())
        a_vals = ak.to_numpy(ak.flatten(a[same_len]))
        b_vals = ak.to_numpy(ak.flatten(b[same_len]))
    else:
        n_multiplicity_mismatch = 0
        a_vals = ak.to_numpy(a)
        b_vals = ak.to_numpy(b)

    stats = compare_values(a_vals, b_vals)
    multiplicity_ok = n_multiplicity_mismatch == 0
    if multiplicity_ok and stats["n_differing"] == 0:
        status = "IDENTICAL"
    elif multiplicity_ok and stats["frac_within_precision"] == 1:
        status = "PRECISION"
    else:
        status = "DIFFERENT"

    if status != "IDENTICAL" and branch not in ID_BRANCHES:
        for i in np.nonzero(event_differs(a, b))[0]:
            differing.setdefault(int(i), []).append(branch)

    row = {"branch": branch, "type": str(a_vals.dtype) + ("[]" if a.ndim > 1 else ""),
           "status": status, "n_events": len(a), "n_events_multiplicity_mismatch": n_multiplicity_mismatch}
    row.update(stats)
    rows.append(row)

for branch in sorted(ref_branches - our_branches):
    # Official NanoAOD files are merged across runs by haddnano, which fills
    # trigger bits a run's menu doesn't have with False. A boolean branch
    # that is False in every matched reference event is such a path, absent
    # from the menu of the run we reprocessed, not a missing output.
    values = ak.to_numpy(ref_m[branch]) if ref_m[branch].ndim == 1 else None
    zero_filled = values is not None and values.dtype == np.bool_ and len(values) and not values.any()
    rows.append({"branch": branch, "status": "ZERO_FILLED_IN_REFERENCE" if zero_filled else "MISSING_IN_OURS"})
for branch in sorted(our_branches - ref_branches):
    rows.append({"branch": branch, "status": "MISSING_IN_REFERENCE"})

order = {"DIFFERENT": 0, "MISSING_IN_OURS": 1, "MISSING_IN_REFERENCE": 2, "PRECISION": 3, "IDENTICAL": 4,
         "ZERO_FILLED_IN_REFERENCE": 5, "NOT_IN_REFERENCE": 6}
df = pd.DataFrame(rows)
df = df.sort_values(by=["status", "n_differing"], key=lambda col: col.map(order) if col.name == "status" else -col.fillna(0))
df.to_csv(branch_report, float_format="%.6g", index=False)

counts = df["status"].value_counts()
summary = [
    "Events in our output:        %d" % len(ours),
    "Events in reference:         %d" % len(ref),
    "Events matched (run, event): %d" % len(i_ours),
    "Our events not in reference: %d" % n_only_ours,
    "Reference events we lost:    %d" % n_only_ref,
]
if n_repeated:
    summary.append("Events repeated in our output: %d" % n_repeated)
if n_repeated_ref:
    summary.append("WARNING: events repeated in the reference: %d" % n_repeated_ref)


def lumi_counts(arrays):
    """{(run, lumi): number of events}"""
    pairs, n = np.unique(np.stack([ak.to_numpy(arrays["run"]), ak.to_numpy(arrays["luminosityBlock"])], axis=1),
                         axis=0, return_counts=True)
    return {(int(run), int(lumi)): int(k) for (run, lumi), k in zip(pairs, n)}


# The lumi sections our jobs processed in full must have as many events as in
# the reference; of the others, only the events read are expected.
short_lumis = []
if processed is None:
    summary.append("WARNING: no list of the events our jobs read: events we lost can't be seen")
else:
    our_counts, ref_counts = lumi_counts(ours), lumi_counts(ref)
    complete = [tuple(pair) for pair in processed["complete_lumis"]]
    short_lumis = [(pair, our_counts.get(pair, 0), ref_counts.get(pair, 0)) for pair in complete
                   if our_counts.get(pair, 0) != ref_counts.get(pair, 0)]
    summary.append("Fully processed lumis:       %d, event counts differ in %d" % (len(complete), len(short_lumis)))
    if processed["unknown_jobs"]:
        summary.append("WARNING: no list of the events read by jobs %s: events they lost can't be seen"
                       % ", ".join(map(str, processed["unknown_jobs"])))
summary += [
    "",
    "Branches compared: %d" % len(common),
]
for status in order:
    summary.append("  %-24s %d" % (status, counts.get(status, 0)))

lumi_mismatch = int(np.sum(ak.to_numpy(ours_m["luminosityBlock"]) != ak.to_numpy(ref_m["luminosityBlock"])))
if lumi_mismatch:
    summary.append("WARNING: %d matched events have a different luminosityBlock" % lumi_mismatch)

failures = []
if not len(i_ours):
    failures.append("no events in common")
if n_only_ours:
    failures.append("%d of our events aren't in the reference" % n_only_ours)
if n_only_ref:
    failures.append("%d reference events are missing from our output" % n_only_ref)
if n_repeated:
    failures.append("%d events are repeated in our output" % n_repeated)
if short_lumis and not (n_only_ours or n_only_ref or n_repeated):
    failures.append("event counts differ in %d fully processed lumis" % len(short_lumis))
for status in ("DIFFERENT", "MISSING_IN_OURS", "MISSING_IN_REFERENCE"):
    if counts.get(status, 0):
        failures.append("%d branches %s" % (counts[status], status))
if not failures:
    # Tier-neutral: also used for AOD comparisons (flattened by aod_dump.py).
    verdict = "PASS: output reproduces the official reference" + (
        " (up to stored float precision)" if counts.get("PRECISION", 0) else " bit-for-bit")
else:
    verdict = "FAIL: " + "; ".join(failures)
summary += ["", verdict]
if not_in_reference:
    collections = sorted(set(b[1:] for b in not_in_reference if b.startswith("n") and not "_" in b))
    summary.append("Not stored in the reference, so not compared: %s" % ", ".join(collections))

with open(unmatched_events_file, "w") as out:
    out.write("run,luminosityBlock,event,missing_in\n")
    for arrays, mask, missing_in in ((ours, only_ours, "reference"), (ref, only_ref, "ours")):
        columns = [ak.to_numpy(arrays[name])[mask].tolist() for name in ID_BRANCHES]
        for row in sorted(zip(*columns)):
            out.write("%d,%d,%d,%s\n" % (row + (missing_in,)))
if n_only_ours or n_only_ref:
    summary += ["", "Unmatched events are listed in %s." % os.path.basename(unmatched_events_file)]
if short_lumis:
    summary += ["", "Fully processed lumis whose event counts differ (events we lost, or a lumi whose RAW events",
                "are spread over files we didn't read):"]
    for (run, lumi), n_ours, n_ref in short_lumis[:20]:
        summary.append("  run %d lumi %d: %d events, %d in the reference" % (run, lumi, n_ours, n_ref))
    if len(short_lumis) > 20:
        summary.append("  ... and %d more" % (len(short_lumis) - 20))

ids = {name: ak.to_numpy(ours_m[name]) for name in ID_BRANCHES}
with open(differing_events_file, "w") as out:
    out.write("run,luminosityBlock,event,branches\n")
    for i in sorted(differing, key=lambda i: (ids["run"][i], ids["luminosityBlock"][i], ids["event"][i])):
        out.write("%d,%d,%d,%s\n" % (ids["run"][i], ids["luminosityBlock"][i], ids["event"][i],
                                      " ".join(differing[i])))
if differing:
    summary += ["", "%d matched events differ (all in %s):" % (len(differing), os.path.basename(differing_events_file))]
    for i in sorted(differing)[:20]:
        summary.append("  run %d lumi %d event %d: %s" % (ids["run"][i], ids["luminosityBlock"][i], ids["event"][i],
                                                          " ".join(differing[i])))

different = df[df["status"] == "DIFFERENT"]
# A collection whose object count differs makes every one of its branches
# DIFFERENT; report that once per collection instead of once per branch.
multiplicity = different[different["n_events_multiplicity_mismatch"] > 0]
if len(multiplicity):
    summary += ["", "Collections whose object count differs:"]
    collections = sorted((b[1:] for b in common if b.startswith("n") and any(x.startswith(b[1:] + "_") for x in common)),
                         key=len, reverse=True)

    def collection_of(branch):
        return next((c for c in collections if branch.startswith(c + "_")), branch)

    by_collection = multiplicity.groupby(multiplicity["branch"].map(collection_of))
    for collection, group in by_collection:
        summary.append("  %-40s count differs in %d events (%d branches affected)"
                       % (collection, group["n_events_multiplicity_mismatch"].max(), len(group)))
valued = different[different["n_differing"] > 0]
if len(valued):
    summary += ["", "Branches with differing values (most first; compared where object counts agree):"]
    for _, r in valued.head(50).iterrows():
        summary.append("  %-40s %6d of %6d values differ, max |diff| %.4g%s"
                       % (r["branch"], r["n_differing"], r["n_values"], r["max_abs_diff"],
                          "" if np.isnan(r["wilcoxon_p"]) else ", mean shift %.3g (Wilcoxon p %.2g)"
                          % (r["mean_diff"], r["wilcoxon_p"])))
    if len(valued) > 50:
        summary.append("  ... and %d more (see %s)" % (len(valued) - 50, branch_report))
missing = df[df["status"] == "MISSING_IN_OURS"]["branch"].tolist()
if missing:
    summary += ["", "Branches in the reference but missing from our output:", "  " + ", ".join(missing)]
extra = df[df["status"] == "MISSING_IN_REFERENCE"]["branch"].tolist()
if extra:
    summary += ["", "Branches in our output but missing from the reference:", "  " + ", ".join(extra)]

print("\n".join(summary))
with open(summary_file, "w") as f:
    f.write("\n".join(summary) + "\n")

if len(i_ours) == 0:
    raise ValueError("No events in common between " + merged_nano + " and " + reference_root)
