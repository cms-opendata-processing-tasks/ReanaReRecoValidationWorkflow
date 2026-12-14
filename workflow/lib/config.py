"""Workflow parameters: parsing, what the record implies, and validation.

The Snakefile calls load_settings(config) once; rules only read the
returned Settings. Plain Python (3.8, the REANA engine's)
"""
import http.client
import json
import os
import time
import urllib.request

import record

OPENDATA_API = "https://opendata.cern.ch/api/records/"
REANA_COMPAT_VERSIONS = ("0.9", "none")
STEP_BACKENDS = ("htcondorcern", "kubernetes")
# Images of releases whose XRootD client can't read today's EOS (CMSSW_5_3_8's
# segfaults logging in to eospublic): their first step's input is copied into
# the workspace with a current client and staged (rules/stage_input.smk).
OLD_XROOTD_OS = ("slc5", "slc6")
COMPARISON_TIERS = ("nanoaod", "aod")
# Recipe fields a recipe_override may set, per step ("image" only matters
# when the Snakefile is parsed: it sets the step's container).
OVERRIDE_FIELDS = ("release", "global_tag", "scram_arch", "config", "image")
# Steps a recipe_override may name besides the record's: the earlier
# reconstruction pass resolve_recipe.py may find in the provenance.
EXTRA_OVERRIDE_STEPS = ("prompt",)
# reana-client parses the Snakefile with no parameters to validate it: then
# there is no record, and this placeholder chain is used.
PLACEHOLDER_STEPS = ["reco"]


def validating():
    """REANA 0.95 validates server-side, in a sandbox without network that
    passes reana.yaml's default parameters (not the -p ones): there the record
    isn't fetched and run-time checks are skipped."""
    return bool(os.environ.get("REANA_VALIDATION_WORK_DIR"))


def fetch_record(recid, attempts=3):
    """The record's metadata from the Open Data API (all of it: the API can't
    select fields, and file indices make some records 16 MB)."""
    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(OPENDATA_API + str(recid), timeout=120) as resp:
                return json.load(resp)["metadata"]
        except (OSError, ValueError, http.client.HTTPException) as error:
            if attempt == attempts - 1:
                raise
            print("Open Data API: %r, retrying" % error)
            time.sleep(5)


def step_images(meta, steps, override):
    """{step: image}: recipe_override's image, else the OS of the step's
    SCRAM arch (override, else from its release: override, else the record's)."""
    images = {}
    for step in steps:
        fields = override.get(step, {})
        release = fields.get("release") or record.record_release(meta, step)
        arch = fields.get("scram_arch") or record.scram_arch_for(release)
        image = fields.get("image") or record.image_for_arch(arch)
        if not image:
            raise ValueError(
                "No image for the %s step: the record gives no release for it%s. Set its release, scram_arch "
                "or image in recipe_override, e.g. '{\"%s\": {\"release\": \"CMSSW_4_2_3\"}}'"
                % (step, "" if not release else " that the release series table knows (%s)" % release, step))
        images[step] = image
    return images


def validated_runs_table(meta, fetch):
    """The record's linked lists of validated runs, as ValidatedRuns entries
    (scripts/validated_runs.py) that apply to every run."""
    linked = []
    for recid in record.linked_recids(meta):
        try:
            linked.append(fetch(recid))
        except (OSError, ValueError, http.client.HTTPException) as error:
            print("Linked record %s: %r, skipped" % (recid, error))
    return [{"file": path} for path in record.validated_runs_files(linked)]


def mgm_for(path):
    """The EOS instance serving a bare /eos/... path."""
    return "root://eospublic.cern.ch" if path.startswith("/eos/opendata/") else "root://eoscms.cern.ch"


def parse_override(value):
    """recipe_override: {step: {field: value}}, as a mapping or a JSON string."""
    if not value:
        return {}
    override = json.loads(value) if isinstance(value, str) else dict(value)
    for step, fields in override.items():
        unknown = set(fields) - set(OVERRIDE_FIELDS)
        if unknown:
            raise ValueError("recipe_override for %s: unknown fields %s (allowed: %s)"
                             % (step, sorted(unknown), ", ".join(OVERRIDE_FIELDS)))
    return override


def text(config, key, default=""):
    value = config.get(key, default)
    return default if value is None else str(value).strip()


class Settings(object):
    """Everything the rules need, resolved from the parameters and the record."""

    def __init__(self, config, workflow_dir="workflow", workspace=".", fetch=fetch_record):
        self.record_id = text(config, "record_id")
        self.recipe_override = parse_override(config.get("recipe_override", ""))
        # The record decides the steps (its tier), each step's image (its
        # release's build) and the validated runs (the lists it links).
        if self.record_id and not validating():
            meta = fetch(self.record_id)
            meta.setdefault("recid", self.record_id)
            self.record_title = meta["title"]
            self.steps = record.steps_for(meta)
            self.comparison_tier = record.comparison_for(meta)
            self.images = step_images(meta, self.steps, self.recipe_override)
            self.validated_runs_table = validated_runs_table(meta, fetch)
            print("Record %s (%s): steps %s, images %s, %d list(s) of validated runs"
                  % (self.record_id, self.record_title, ",".join(self.steps),
                     ", ".join("%s %s" % (s, i.rsplit("/", 1)[-1]) for s, i in self.images.items()),
                     len(self.validated_runs_table)))
        else:
            self.record_title = ""
            self.steps = list(PLACEHOLDER_STEPS)
            self.comparison_tier = "aod"
            self.images = {s: record.IMAGE_BY_OS["slc7"] for s in self.steps}
            self.validated_runs_table = []
        self.first_step, self.final_step = self.steps[0], self.steps[-1]
        if self.comparison_tier not in COMPARISON_TIERS:
            raise ValueError("comparison_tier must be one of %s (got '%s')"
                             % (", ".join(COMPARISON_TIERS), self.comparison_tier))
        unknown = set(self.recipe_override) - set(self.steps) - set(EXTRA_OVERRIDE_STEPS)
        if unknown:
            raise ValueError("recipe_override names steps %s not in the record's %s"
                             % (sorted(unknown), self.steps))

        self.num_files = int(text(config, "num_files", "1"))
        # Jobs per input file: its validated lumi sections split into this many
        # jobs (plan_inputs.py); job j reads file (j-1)//jobs_per_file + 1.
        self.jobs_per_file = int(text(config, "jobs_per_file", "1"))
        if self.jobs_per_file < 1:
            raise ValueError("jobs_per_file must be at least 1 (got %d)" % self.jobs_per_file)
        self.events_per_job = int(text(config, "eventsPerJob", "1"))
        self.jobs = list(range(1, self.num_files * self.jobs_per_file + 1))

        # RAW input: a curated list under workflow/raw_files/, or else the
        # record's RAW parent dataset in DAS (resolve_raw, at run time).
        self.raw_file_list = text(config, "raw_file_list")
        self.resolve_raw = not self.raw_file_list
        if self.resolve_raw:
            self.input_files_path = "raw_input_files.txt"
            self.eos_mgm_url = mgm_for("/eos/cms/")
        else:
            self.input_files_path = os.path.join(workflow_dir, "raw_files", self.raw_file_list)
            with open(self.input_files_path) as f:
                files = [line.strip() for line in f if line.strip()]
            if self.num_files > len(files):
                raise ValueError("num_files (%d) exceeds the %d files listed in %s"
                                 % (self.num_files, len(files), self.input_files_path))
            mgms = set(mgm_for(p) for p in files)
            if len(mgms) != 1:
                raise ValueError("%s mixes EOS instances %s" % (self.input_files_path, sorted(mgms)))
            self.eos_mgm_url = mgms.pop()

        # Reference: the record's files, or a curated list under
        # workflow/reference_files/ (when the record's own files are gone).
        self.reference_file_list = text(config, "reference_file_list")
        self.reference_urls = []
        if self.reference_file_list:
            path = os.path.join(workflow_dir, "reference_files", self.reference_file_list)
            with open(path) as f:
                files = [line.strip() for line in f if line.strip()]
            if not files:
                raise ValueError("%s lists no files" % path)
            self.reference_urls = [p if p.startswith("root://") else mgm_for(p) + "/" + p for p in files]

        # Results go to their own subfolder of eos_outdir, by default named
        # after the input and record plus the start of the REANA workspace id.
        # Required in a real run; reana-client's validation parse has no parameters at all.
        self.eos_outdir = text(config, "eos_outdir")
        if config and not validating() and not self.eos_outdir.startswith("/eos/"):
            raise ValueError("eos_outdir must be an EOS directory you can write to, e.g. "
                             "-p eos_outdir=/eos/user/<x>/<you>/validation (got '%s')" % self.eos_outdir)
        input_name = "dasraw" if self.resolve_raw else os.path.splitext(os.path.basename(self.raw_file_list))[0]
        self.results_name = text(config, "results_name") or "%s_rec%s_%s" % (
            input_name, self.record_id or "0", os.path.basename(os.path.abspath(workspace))[:8])
        self.eos_path = os.path.join(self.eos_outdir, self.results_name)
        # Also keep the reprocessed files: copied to <eos_path>/<final step>/.
        self.store_outputs = text(config, "store_outputs", "false").lower() in ("1", "true", "yes")

        self.cache_dir = text(config, "cache_dir")
        self.htcondor_max_runtime = text(config, "htcondor_max_runtime", "workday")
        # Where the cmsRun steps run, and their memory: HTCondor's request or
        # the Kubernetes limit (2013 pPb prompt reco peaks at 7.4 GB). And the
        # Kubernetes memory limit of the comparison jobs ("" = the cluster
        # default, 3 GiB on reana-qa).
        self.step_backend = text(config, "step_backend", "htcondorcern")
        if self.step_backend not in STEP_BACKENDS:
            raise ValueError("step_backend must be one of %s (got '%s')" % (STEP_BACKENDS, self.step_backend))
        self.step_memory_gb = int(text(config, "step_memory_gb", "6"))
        self.comparison_memory = text(config, "comparison_memory")
        # "0.9": the REANA 0.9.4 workarounds (rules/reana094_htcondor.smk).
        compat = config.get("reana_compat", "0.9")
        self.reana_compat = str(compat).strip() if compat else "none"
        if self.reana_compat not in REANA_COMPAT_VERSIONS:
            raise ValueError("reana_compat must be one of %s (got '%s')" % (REANA_COMPAT_VERSIONS, self.reana_compat))
        # Each job's first-step events are staged into the workspace: always
        # with the 0.9 workarounds; on 0.95 when the first step's release has an
        # old XRootD client, from a copy made with a current one.
        if self.step_backend == "kubernetes" and self.reana_compat != "none":
            raise ValueError("step_backend kubernetes needs reana_compat none: REANA 0.9.4 can't set the "
                             "memory of Kubernetes jobs")
        # The old clients fail on HTCondor nodes only (CMSSW_5_3_8 reads
        # eospublic fine on Kubernetes), so Kubernetes steps read directly.
        first_os = self.images[self.first_step].rsplit("/", 1)[-1].split("-", 1)[0]
        self.copy_input = (self.reana_compat == "none" and self.step_backend == "htcondorcern"
                           and first_os in OLD_XROOTD_OS)
        self.stage_inputs = self.reana_compat == "0.9" or self.copy_input

        # Debugging only.
        self.lumis_to_process = text(config, "lumis_to_process")
        # "run:event,..." (or run:event-run:event ranges): only these events
        # of each job's input are processed (first step and staging).
        self.events_to_process = text(config, "events_to_process").replace(" ", "")

    def step_before(self, step):
        """The step whose output this step reads ("" for the first)."""
        i = self.steps.index(step)
        return self.steps[i - 1] if i else ""


def load_settings(config, workflow_dir="workflow", workspace="."):
    return Settings(config, workflow_dir, workspace)
