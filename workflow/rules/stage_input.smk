# Each job's first-step events, copied into the workspace before the step runs
# (cfg.stage_inputs): with the REANA 0.9.4 workarounds, because HTCondor jobs
# there get no Kerberos ticket to read CMS EOS (rules/reana094_htcondor.smk);
# on REANA 0.95, for releases whose XRootD client can't read today's EOS
# (cfg.copy_input: CMSSW_5_3_8 segfaults logging in to eospublic). Then each
# input file is first copied whole with a current client, once for all of its
# jobs (jobs_per_file), each job's events are cut from that copy, and the copy
# is deleted when its last job is staged.
#
# STAGE_WAIT (set before this include): extra inputs of stage_input, e.g. the
# 0.9 job chain.
STAGED_INPUT = "inputs/job_{jobIndex}.root"
COPIED_INPUT = "inputs/full_{fileIndex}.root"

def file_of(job):
    """The input file (1-based) a job reads: a file's jobs are consecutive plan lines."""
    return (int(job) - 1) // cfg.jobs_per_file + 1

def copied_input(wildcards):
    return COPIED_INPUT.replace("{fileIndex}", str(file_of(wildcards.jobIndex)))

def first_step_input():
    return "--input file:" + STAGED_INPUT.replace("{jobIndex}", "{wildcards.jobIndex}")

def extra_step_inputs(step):
    return [STAGED_INPUT] if step == cfg.first_step else []

if cfg.copy_input:
    rule copy_input:
        input:
            JOB_INPUTS
        output:
            temporary(COPIED_INPUT)
        params:
            # The plan line of the file's first job holds its path.
            job=lambda wildcards: (int(wildcards.fileIndex) - 1) * cfg.jobs_per_file + 1
        container:
            PYTHON_CONTAINER
        shell:
            """
            set -e
            source workflow/scripts/python_libs.sh xrootd
            python3 workflow/scripts/copy_input.py {input} {params.job} {cfg.eos_mgm_url} {output}
            """

rule stage_input:
    input:
        JOB_INPUTS,
        "recipe/" + cfg.first_step + ".sh",
        STAGE_WAIT,
        copied_input if cfg.copy_input else [],
        ["results/cache/job_{jobIndex}.txt"] if cfg.cache_dir else []
    output:
        STAGED_INPUT
    params:
        cache="--cache-file results/cache/job_{jobIndex}.txt" if cfg.cache_dir else "",
        source=(lambda wildcards: "--input-file " + copied_input(wildcards)) if cfg.copy_input else ""
    container:
        step_image(cfg.first_step)
    resources:
        kerberos=True
    shell:
        """
        {EVENTS_ENV}bash workflow/scripts/stage_input.sh --job {wildcards.jobIndex} --step {cfg.first_step} --plan {JOB_INPUTS} \\
            --mgm {cfg.eos_mgm_url} --events {cfg.events_per_job} --output {output} {params.cache} {params.source}
        """

rule unstage_input:
    input:
        "results/" + cfg.first_step + "_{jobIndex}_confirm.txt",
        STAGED_INPUT
    output:
        "results/staged/unstaged_{jobIndex}.txt"
    container:
        PYTHON_CONTAINER
    shell:
        """
        rm -f inputs/job_{wildcards.jobIndex}.root
        mkdir -p results/staged
        echo "removed the staged input of job {wildcards.jobIndex}" > {output}
        """

STAGE_TARGETS = [expand("results/staged/unstaged_{jobIndex}.txt", jobIndex=cfg.jobs)]
