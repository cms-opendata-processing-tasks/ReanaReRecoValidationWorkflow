import json
import struct
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import uproot

# Usage: select_reference_aod.py <ours_flat.root> <reference_urls.txt> <reference_files.txt> <reference_events.txt>
#            <processed_events.json>
#
# AOD-tier counterpart of select_reference.py. Official AOD/RECO records are
# EDM files (thousands of them), where reading event IDs of every event
# would be slow. Instead each file's LuminosityBlocks tree - one entry per
# lumi section - is scanned for our (run, lumi) pairs, which needs only a
# few kB per file. Outputs the files holding our lumi sections, and the
# events aod_dump.py reads from them: ours, plus those our jobs read or should
# have read (processed_events.py), so that events we lost are in the reference.
ours_flat = sys.argv[1]
urls_file = sys.argv[2]
files_out = sys.argv[3]
events_out = sys.argv[4]
processed = json.load(open(sys.argv[5]))
complete_lumis = set(tuple(l) for l in processed["complete_lumis"])

with uproot.open(ours_flat) as f:
    ours = f["Events"].arrays(["run", "luminosityBlock", "event"], library="np")
our_lumis = set(zip(ours["run"].tolist(), ours["luminosityBlock"].tolist()))
print("Our file: %d events in %d (run, lumi) sections" % (len(ours["run"]), len(our_lumis)))
if not our_lumis:
    raise ValueError(ours_flat + " has no events")
pairs = sorted(our_lumis | complete_lumis | set((r, l) for r, l, _ in processed["partial_events"]))
# LuminosityBlockAuxiliary stores its id as big-endian (run, lumi) uint32s.
patterns = [struct.pack(">II", run, lumi) for run, lumi in pairs]

urls = [line.strip() for line in open(urls_file) if line.strip()]


def scan(url):
    for attempt in range(1, 5):
        try:
            tree = uproot.open(url, timeout=300)["LuminosityBlocks"]
            blobs = tree["LuminosityBlockAuxiliary"].array(uproot.AsJagged(uproot.AsDtype("u1")), library="np")
            data = [bytes(b) for b in blobs]
            return url, [p for p in patterns if any(p in b for b in data)]
        except Exception as e:
            if attempt == 4:
                raise
            print("  retrying %s after error: %r" % (url, e))
            time.sleep(10 * attempt)


print("Scanning lumi sections of %d reference files" % len(urls))
with ThreadPoolExecutor(16) as pool:
    hits = [(url, found) for url, found in pool.map(scan, urls) if found]

found_patterns = set(p for _, found in hits for p in found)
missing = [pair for pair, p in zip(pairs, patterns) if p not in found_patterns]
for url, found in hits:
    print("  %s: %d of our lumi sections" % (url, len(found)))
if missing:
    print("WARNING: %d of our lumi sections are not in the reference record: %s" % (len(missing), missing))
if not hits:
    raise ValueError("None of the %d reference files contain our lumi sections" % len(urls))

with open(files_out, "w") as f:
    f.write("\n".join(url for url, _ in hits) + "\n")
events = set(zip(ours["run"].tolist(), ours["event"].tolist())) | set((r, e) for r, _, e in processed["partial_events"])
with open(events_out, "w") as f:
    f.writelines("%d:%d:all\n" % pair for pair in sorted(complete_lumis))
    f.writelines("%d:%d\n" % pair for pair in sorted(events))
print("Wrote %d reference files, %d whole lumi sections and %d events" % (len(hits), len(complete_lumis), len(events)))
