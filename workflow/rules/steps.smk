# The cmsRun steps the record's tier needs (e.g. reco -> pat -> nano), one
# job per input file, run by scripts/run_step.sh from the recipes.

# Each step's release, arch, global tag and config, with their sources:
# recipe/<step>.json, recipe/<step>.sh for the scripts, and recipe/<step>.passes,
# the cmsRun passes of the step: usually just the step, but the reco step
# starts with a prompt reco pass when the reference was made from prompt RECO
# (resolve_recipe.py finds that in the provenance; it writes recipe/reco_prompt.sh).
RECIPES = ["recipe/%s.%s" % (step, ext) for step in cfg.steps for ext in ("json", "sh", "passes")]

rule resolve_recipe:
    input:
        metadata="record_metadata.json",
        provenance=PROVENANCE
    output:
        RECIPES
    params:
        steps=",".join(cfg.steps),
        override=json.dumps(cfg.recipe_override),
        images=json.dumps(cfg.images)
    container:
        PYTHON_CONTAINER
    shell:
        """
        set -e
        source workflow/scripts/python_libs.sh xrootd
        python3 workflow/scripts/resolve_recipe.py {input.metadata} {input.provenance} recipe {params.steps} \\
            --override '{params.override}' --images '{params.images}'
        """

def step_inputs(step):
    """What a step reads: the plan for the first step, else the step before."""
    before = cfg.step_before(step)
    return step_done(before) if before else [JOB_INPUTS]

def input_args(step):
    """run_step.sh's input arguments ({wildcards.jobIndex} is filled in by the shell directive)."""
    before = cfg.step_before(step)
    if before:
        return "--input file:results/" + before + "_{wildcards.jobIndex}.root"
    return "--plan " + JOB_INPUTS + " --mgm " + cfg.eos_mgm_url + " " + first_step_input()

def cleanup_inputs(step):
    """A step's output is removed once the next step has used it. Steps two
    apart: the next step only starts once the output before it is gone."""
    i = cfg.steps.index(step)
    return ["results/cleanup/" + cfg.steps[i - 2] + "_cleanup_{jobIndex}.txt"] if i >= 2 else []

for _step in cfg.steps:
    rule:
        name: _step
        input:
            step_inputs(_step),
            cleanup_inputs(_step),
            extra_step_inputs(_step),
            CACHE_JOB,
            "recipe/" + _step + ".sh",
            "recipe/" + _step + ".passes"
        output:
            temporary("results/" + _step + "_{jobIndex}_confirm.txt")
        params:
            step=_step
        container:
            STEP_CONTAINER[_step]
        resources:
            **STEP_RESOURCES
        shell:
            (EVENTS_ENV if _step == cfg.first_step else "")
            + "bash workflow/scripts/run_step.sh --step {params.step} --job {wildcards.jobIndex}"
            " --events " + str(cfg.events_per_job) + " " + input_args(_step)
            + (" --cache-file results/cache/job_{wildcards.jobIndex}.txt" if cfg.cache_dir else "")
            + " " + RUN_STEP_COMPAT_ARGS

# Removes a step's output once the next step is done with it (and it's cached).
for _step in cfg.steps[:-1]:
    _next = cfg.steps[cfg.steps.index(_step) + 1]
    rule:
        name: _step + "_cleanup"
        input:
            step_done(_next),
            cache_stored(_step)
        output:
            "results/cleanup/" + _step + "_cleanup_{jobIndex}.txt"
        params:
            step=_step
        container:
            PYTHON_CONTAINER
        shell:
            """
            rm -f results/{params.step}_{wildcards.jobIndex}.root
            mkdir -p results/cleanup
            echo "removed results/{params.step}_{wildcards.jobIndex}.root" > {output}
            """

STEP_CLEANUPS = [expand("results/cleanup/" + s + "_cleanup_{jobIndex}.txt", jobIndex=cfg.jobs) for s in cfg.steps[:-1]]
