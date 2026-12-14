"""Copies one job's input file into the workspace with a current XRootD client,
for releases whose own client can't read today's EOS (rules/stage_input.smk).

Usage: copy_input.py <job_inputs.txt> <job> <mgm> <output>
"""
import os
import sys

from XRootD import client

plan, job, mgm, output = sys.argv[1], int(sys.argv[2]), sys.argv[3], sys.argv[4]
with open(plan) as f:
    path = f.read().splitlines()[job - 1].split("\t")[0]
source = path if path.startswith("root://") else mgm + "/" + path
print("Copying %s to %s" % (source, output))
# The client needs an absolute destination.
destination = os.path.abspath(output)
os.makedirs(os.path.dirname(destination), exist_ok=True)
process = client.CopyProcess()
process.add_job(source, destination, force=True)
status = process.prepare()
if not status.ok:
    sys.exit("prepare failed: %s" % status.message)
status, results = process.run()
if not status.ok or not results or not results[0]["status"].ok:
    detail = results[0]["status"].message if results else status.message
    sys.exit("copy failed: %s" % detail)
print("done")
