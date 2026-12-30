"""Which events the jobs' first steps read, for the comparison: a reference
event our reprocessing read (or should have read) but didn't write is lost.

    processed_events.py <out.json> <number of jobs> <metrics dir> [<job_inputs.txt>]

Reads <metrics dir>/input_<job>.events, written by cmsrun_step.sh from the
cmsRun log: a first line saying how the job ended, then "run lumi event" per
event read, in order. The first line is
  all       the input ended before eventsPerJob: every lumi section is complete
  limited   stopped at eventsPerJob: the last lumi section read may be partial
  selected  only events_to_process were read: no lumi section is complete
With job_inputs.txt (the plan), an "all" job's planned lumi sections count as
complete even if no event of them was read. It isn't given with
lumis_to_process, whose ranges can name lumi sections the file doesn't have.

Writes {"complete_lumis": [[run, lumi], ...],     every event is expected
        "partial_events": [[run, lumi, event], ...],   events read of the other lumis
        "unknown_jobs": [job, ...]}               jobs with no usable list
"""
import json
import os
import sys


def planned_lumis(line):
    """The (run, lumi) pairs of a plan line, "<path>[<TAB>run:a-run:b,...]"."""
    lumis = set()
    for item in (line.rstrip("\n").split("\t") + [""])[1].split(","):
        if item:
            first, _, last = item.partition("-")
            run, a = first.split(":")
            b = last.split(":")[1] if last else a
            lumis.update((int(run), lumi) for lumi in range(int(a), int(b) + 1))
    return lumis


def read_events(path):
    """(first line, [(run, lumi, event), ...]) of a job's list; ("", []) without one."""
    if not os.path.exists(path):
        return "", []
    with open(path) as f:
        ended = f.readline().strip()
        return ended, [tuple(int(n) for n in line.split()) for line in f if line.strip()]


def merge(jobs):
    """jobs: [(ended, events, planned lumis)], one per job."""
    complete, partial, events, unknown = set(), set(), set(), []
    for number, (ended, job_events, planned) in enumerate(jobs, 1):
        read = set(e[:2] for e in job_events)
        events.update(job_events)
        if ended == "all":
            complete |= read | planned
        elif ended == "limited" and job_events:
            last = job_events[-1][:2]
            complete |= read - {last}
            partial |= {last} | (planned - read)
        else:
            partial |= read | planned
            if ended != "selected":
                unknown.append(number)
    # A lumi section spread over two jobs' files is complete only if both finished it.
    complete -= partial
    return {"complete_lumis": sorted(complete),
            "partial_events": sorted(e for e in events if e[:2] not in complete),
            "unknown_jobs": unknown}


def main(out, n_jobs, metrics_dir, plan=None):
    lines = [line for line in open(plan) if line.strip()] if plan else [""] * int(n_jobs)
    jobs = []
    for job in range(1, int(n_jobs) + 1):
        ended, events = read_events(os.path.join(metrics_dir, "input_%d.events" % job))
        jobs.append((ended, events, planned_lumis(lines[job - 1])))
    merged = merge(jobs)
    with open(out, "w") as f:
        json.dump(merged, f)
    print("Read by our jobs: %d complete lumi sections, %d events of partly read ones"
          % (len(merged["complete_lumis"]), len(merged["partial_events"])))
    if merged["unknown_jobs"]:
        print("WARNING: no list of the events read by jobs %s" % merged["unknown_jobs"])


if __name__ == "__main__":
    main(*sys.argv[1:])
