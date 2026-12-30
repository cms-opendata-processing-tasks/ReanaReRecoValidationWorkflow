# RAW reprocessing validation on REANA

Reruns the official CMS processing of an Open Data record's RAW input and
checks that the output reproduces the record's files, event by event and
branch by branch. Given only a record id, the workflow finds:

- the steps and comparison from the record's data tier,
  each step's image from the OS of its release's build, and the
  validated runs from the lists the record links.
- the RAW input: the record's RAW parent dataset in DAS, its files on CMS
  EOS disk, restricted to the validated lumi sections;
- each step's recipe (CMSSW release, SCRAM arch, global tag, config) from
  the record and the reference files' own provenance.

The validation of the reprocessing workflow is based on reprocessing RAW events and comparing them to the published files of the same processing. The reprocessed events should be an exact match to the published reference when using the correct software versions configurations.

The events are paired by run and event, after which files are either compared based on all shared branches (AOD/RECO) or flattened into NanoAOD-style formats where selected branches are compared. The comparison itself is done with np.equal and the reprocessing is reported as IDENTICAL (bit-for-bit equal), PRECISION (last bit of value can differ) or DIFFERENT (anyhthing larger / different amount of objects). PASS also needs the same events on both sides: it fails if an event we wrote isn't in the reference, or if the reference has an event our jobs read, or one of a lumi section they processed in full, that is missing from our output (`results/unmatched_events.csv` lists them), and if either side has a branch the other lacks. Two cases are listed but don't fail: trigger bits that are False in every matched reference event (another run's menu), and collections whose product isn't stored in the reference files. Note that only event-level content is compared. Lumi/run-level products and AOD/RECO collections outside the flattened set are outside the comparison.



```
reana-client run -w val_30520 -f reana.yaml -p record_id=30520 -p eos_outdir=/eos/user/<x>/<you>/validation
```

The result is `results/comparison_summary.txt` ("PASS: output reproduces the
official reference bit-for-bit", or the differing branches) and
`results/branch_comparison.csv`, also copied to `<eos_outdir>/<results_name>/`.

## Setup

### What you need

- **REANA access** with access to [reana.cern.ch](https://reana.cern.ch)
  and to CERN HTCondor (batch): every cmsRun step runs there.
- **CMS grid certificate** for the default input, the
  record's RAW parent found in DAS: CMS RAW files on `/eos/cms` and DAS are
  CMS-only. Without them, only curated lists of public RAW
  (`raw_file_list`, files under `/eos/opendata`) can be used.
- **An EOS directory you can write to** for the results (`eos_outdir`), for
  example under `/eos/user/<x>/<you>/`.

### Once

```
pip install reana-client
export REANA_SERVER_URL=https://reana.cern.ch
export REANA_ACCESS_TOKEN=<your token from reana.cern.ch>

# Add Kerberos token to REANA 
reana-client secrets-add --env CERN_USER=<you> --env CERN_KEYTAB=.keytab --file ~/.keytab

#Valid Grid proxy
voms-proxy-init -voms cms -rfc -valid 192:00
reana-client secrets-add --overwrite --file /tmp/x509up_u$(id -u) \
    --env VOMSPROXY_FILE=x509up_u$(id -u) --env VONAME=cms

```
### Running
```
reana-client run -w val_<record>  -p record_id=<record> -p eos_outdir=/eos/user/<x>/<you>/validation [-p num_files=3 -p eventsPerJob=100]
reana-client status -w val_<record>
reana-client ls -w val_<record> results/
```



## Parameters

| Parameter | Default | Meaning |
|---|---|---|
| `record_id` | | The official derived record (NanoAOD, AOD or RECO) to reproduce. |
| `raw_file_list` | DAS | A list under `workflow/raw_files/` instead of the DAS lookup (for records whose RAW parent isn't in DAS, e.g. 2011 heavy ion). |
| `reference_file_list` | record | A list under `workflow/reference_files/` (`/eos/...` paths or `root://` URLs) used as the reference instead of the record's files, e.g. staged prompt AOD when the record's RECO is deleted. |
| `num_files` | 1 | Jobs, one per input file with validated lumis. |
| `jobs_per_file` | 1 | Jobs per input file: its validated lumi sections are split into this many jobs of consecutive lumis (a 2013 pPb RAW file has 2 lumis of ~6000 events, ~6 h of reco). `num_files` stays the number of files. |
| `eventsPerJob` | 1 | Events per job. With `reana_compat: "0.9"`, keep a job's input well below 1 GB (2016 RAW: ~0.7 MB/event). |
| `cache_dir` | off | EOS directory caching step outputs between runs (`scripts/step_cache.py`). An output is reused only for the same input, lumis, events, recipe, container and step scripts. |
| `eos_outdir` | **required** | EOS directory you can write to (`/eos/...`) for the results. |
| `store_outputs` | false | Also copy the reprocessed files (each job's final-step output) to `<eos_outdir>/<results_name>/<final step>/`, with `manifest.txt` listing each file's size, RAW input and lumi ranges. |
| `results_name` | input, record, run id | Subfolder of `eos_outdir`. |
| `step_backend` | `htcondorcern` | Where the cmsRun steps run: `htcondorcern`, or `kubernetes` (only with `reana_compat: "none"`; no 1 GB transfer limit, and old releases read EOS directly). |
| `step_memory_gb` | 6 | Memory per cmsRun job in GB: HTCondor's request or the Kubernetes limit (2013 pPb prompt reco peaks at 7.4 GB; reana-qa allows Kubernetes up to 9.5 GiB). |
| `comparison_memory` | cluster default | Kubernetes memory limit of the comparison jobs, e.g. `8Gi` when comparing whole files (reana-qa default 3 GiB, maximum 9.5 GiB). |
| `htcondor_max_runtime` | `workday` | HTCondor job flavour or seconds. |
| `reana_compat` | `"0.9"` | `"0.9"`: the REANA 0.9.4 workarounds (`rules/reana094_htcondor.smk`); `"none"` on REANA 0.95. |
| **Debugging** | | |
| `lumis_to_process` | | `run:lumi[-run:lumi],...` for every job, instead of the validated lumis. |
| `events_to_process` | | `run:event[-run:event],...`: only these events of each job's input are processed (first step and staging), e.g. to rerun single differing events. |
| `recipe_override` | | Recipe fields per step, applied last, for example `{"reco": {"global_tag": "X", "config": "cmsDriver.py reco ..."}}`. Fields: `release`, `global_tag`, `scram_arch`, `config` (a cmsDriver or RunPromptReco.py command, URL, `root://` path or workspace file), `image` (the step's container, for example. `gitlab-registry.cern.ch/cms-cloud/cmssw-docker/slc6-cms`). Step `prompt` sets the prompt reco pass. |

## How a step's recipe is resolved

`scripts/resolve_recipe.py` writes `recipe/<step>.json` with the release,
arch, global tag and config and where each came from. 

1. **record**: the record's methodology text;
2. **provenance**: the reference files' own provenance (`reference_provenance.json`);
3. **override**: `recipe_override`.

## Software versions

Python packages are fixed in `scripts/python_constraints.txt`, and images by
tag in the `Snakefile` and `lib/record.py` (`IMAGE_TAGS`). The exception is
`cc7-cms`: the registry deletes its builds after about five weeks, so its tag
is fixed only where steps run from the CVMFS copy (`reana_compat: "0.9"`), and
it is the latest build elsewhere. An `image` in `recipe_override` without a
tag gets the fixed one, if it is one of these images.

## Layout

```
workflow/
  Snakefile                 config, compat hooks, includes, rule all
  lib/config.py             parameters, validation, what the record implies
  lib/record.py             record parsing shared with resolve_recipe.py
  rules/inputs.smk          record metadata, RAW input, job plan, reference provenance
  rules/steps.smk           recipes, the cmsRun steps, cleanup
  rules/cache.smk           step output cache
  rules/compare_nano.smk    NanoAOD merge and comparison
  rules/compare_aod.smk     AOD flattening and comparison
  rules/metrics.smk         time, memory and size per step
  rules/reana094_htcondor.smk   REANA 0.9.4 workarounds
  scripts/run_step.sh       what a step rule runs: plan, cache, log, compat
  scripts/cmsrun_step.sh    one cmsRun step; also usable by hand on lxplus
  scripts/customise_step.py appended to the step config: input, events, output
  scripts/stage_input.sh    copies a job's events into the workspace (compat)
  scripts/processed_events.py  the events and lumis the jobs read, for the comparison
  scripts/python_constraints.txt  Python package versions of the light rules
  scripts/hardware_report.py  hardware per step and job (results/hardware.*)
  raw_files/                curated RAW file lists
```

## History
This repository was initially a fork of https://github.com/cms-opendata-processing-tasks/FullSimulationReanaWorkflow. It was separated off the fork due to differing in scope and target, as this repository focuses on reproducing results bit to bit to an exact reference, where the other works on reproducing statistically equal data through simulation. 
