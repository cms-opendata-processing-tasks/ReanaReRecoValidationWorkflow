# The reprocessed files (the final step's output of every job), copied to
# <eos_path>/<final step>/ when store_outputs is set, with a manifest of the
# RAW file and lumi ranges each one was made from. Kubernetes, which has the
# /eos/user mount and a Kerberos ticket.

rule store_outputs:
    input:
        expand(step_done(cfg.final_step), jobIndex=cfg.jobs),
        JOB_INPUTS
    output:
        "results/stored_outputs.txt"
    params:
        dest=cfg.eos_path + "/" + cfg.final_step,
        files=" ".join("results/%s_%d.root" % (cfg.final_step, i) for i in cfg.jobs)
    container:
        PYTHON_CONTAINER
    resources:
        kerberos=True
    shell:
        """
        set -e
        mkdir -p {params.dest}
        : > {output}
        job=0
        for f in {params.files}; do
            job=$((job + 1))
            cp "$f" {params.dest}/
            size=$(stat -c %s "$f")
            stored=$(stat -c %s "{params.dest}/$(basename "$f")")
            if [ "$size" != "$stored" ]; then
                echo "[ERROR] $f: copied $stored of $size bytes"; exit 1
            fi
            printf '%s\\t%s\\t%s\\n' "$(basename "$f")" "$size" "$(sed -n "${{job}}p" {JOB_INPUTS})" >> {output}
        done
        cp {output} {params.dest}/manifest.txt
        cat {output}
        """

STORE_TARGETS = ["results/stored_outputs.txt"]
