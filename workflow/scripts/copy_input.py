"""Copies one job's input file into the workspace with a current XRootD client,
for releases whose own client can't read today's EOS (rules/stage_input.smk).

Usage: copy_input.py <job_inputs.txt> <job> <mgm> <output>

resolve_recipe.py uses copy() for the steps' configs, for the same reason.
"""
import os
import sys


def copy(source, output):
    from XRootD import client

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


def main(plan, job, mgm, output):
    with open(plan) as f:
        path = f.read().splitlines()[int(job) - 1].split("\t")[0]
    copy(path if path.startswith("root://") else mgm + "/" + path, output)
    print("done")


if __name__ == "__main__":
    main(*sys.argv[1:5])
