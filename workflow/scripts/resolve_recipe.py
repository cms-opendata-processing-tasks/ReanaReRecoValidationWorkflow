"""Resolves each step's recipe: CMSSW release, SCRAM arch, global tag and
config, and where each came from.

Usage: resolve_recipe.py <record_metadata.json> <reference_provenance.json> <out_dir> <steps>
           [--override JSON] [--images JSON]

Layers, a later one winning over an earlier one:
  record      the Open Data record's methodology text
  provenance  the official reference files' own provenance (reference_provenance.py)
  override    the recipe_override parameter (debugging)

The reco step's process in the provenance is its reconstruction process (a
name containing RECO). Where the reference holds two, as the 2011 heavy-ion
rereco of prompt RECO does (RECO, then ppRECO), the one with the record's
release (else the newer release) is the step, and the other becomes a prompt
reco pass run first in the same job: its release and global tag from the
provenance, its config regenerated from the Tier-0 scenario of the
collision type (RunPromptReco.py), overridable as recipe_override's "prompt".

Writes, per step, <out_dir>/<step>.json (the recipe, with each value's source,
and any earlier pass under "passes"), <out_dir>/<step>.sh (the same recipe as
shell, which run_step.sh and stage_input.sh source: the SLC5 image has no
JSON parser), <out_dir>/<step>_prompt.sh for a prompt pass, <out_dir>/<step>_config.py
for a config on EOS (copied here: old releases' xrdcp crashes on HTCondor nodes), and
<out_dir>/<step>.passes ("<pass> <recipe .sh>" per cmsRun pass, in order).
"""
import argparse
import html
import json
import os
import re
import shlex
import sys
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "lib"))
import record  # noqa: E402

STEP_TYPE = record.STEP_TYPE

# Data customisation the official reprocessing added to a record's cmsDriver
# command (2010 records link no config): without it 2010 RECO differs in HF.
CUSTOMISE_BY_RELEASE_SERIES = {
    "CMSSW_4_2_": "Configuration/GlobalRuns/reco_TLR_42X.customisePPData",
}

# Tier-0 scenario of a prompt reco pass, by the record's collision type.
PROMPT_SCENARIO = {"PbPb": "HeavyIons", "pp": "pp"}

OPENDATA_API = "https://opendata.cern.ch/api/records/"


class Recipe(object):
    """A step's recipe being resolved: each field's value and source."""

    def __init__(self, step):
        self.step = step
        self.values = {}
        self.sources = {}
        self.notes = []
        self.earlier = None   # (process name, provenance entry) of an earlier reconstruction pass

    def set(self, field, value, source):
        if not value:
            return
        old = self.values.get(field)
        if old and old != value:
            self.notes.append("%s: %s (%s) instead of %s (%s)"
                              % (field, value, source, old, self.sources[field]))
        elif old == value:
            source = "%s, confirmed by %s" % (self.sources[field], source)
        self.values[field] = value
        self.sources[field] = source

    def get(self, field):
        return self.values.get(field, "")


record_step = record.record_step


def entry_releases(entry):
    return set(r for r in (entry.get("all_releases") or []) + [entry.get("release", "")] if r)


def step_process(step, provenance, record_release, cmsdriver):
    """((name, entry) of the step's process in the reference provenance,
    (name, entry) of an earlier reconstruction pass or None)."""
    processes = provenance.get("processes", {})
    if step != "reco":
        return (STEP_TYPE[step], processes.get(STEP_TYPE[step], {})), None
    reco = dict((n, e) for n, e in processes.items() if "RECO" in n.upper())
    if not reco:
        # A given cmsDriver command may name its own process (--process RERECO).
        flag = re.search(r"--process[\s=]+(\w+)", cmsdriver or "")
        name = flag.group(1) if flag else "RECO"
        return (name, processes.get(name, {})), None
    if len(reco) == 1:
        return list(reco.items())[0], None
    if len(reco) > 2:
        raise ValueError("The reference provenance has %d reconstruction processes (%s): only a rerun step "
                         "and one earlier pass are supported" % (len(reco), ", ".join(sorted(reco))))
    matching = [n for n in reco if record_release in entry_releases(reco[n])]
    if len(matching) == 1:
        final = matching[0]
    else:
        final = max(reco, key=lambda n: max(record.release_key(r) for r in entry_releases(reco[n]) or ["0"]))
    earlier = [n for n in reco if n != final][0]
    return (final, reco[final]), (earlier, reco[earlier])


def finish(recipe, entry, override, image, record_gt, what):
    """Checks a resolved recipe, sets its SCRAM arch, and checks that the
    step's image (chosen from the record when the workflow was parsed) fits it."""
    step_type = STEP_TYPE[recipe.step]
    if not recipe.get("release") or not recipe.get("global_tag"):
        raise ValueError("No %s release/global tag: %s; set them in recipe_override" % (step_type, what))
    if not recipe.get("config"):
        raise ValueError("No %s config: the record links none; give one in recipe_override" % step_type)

    # The build the reference was made with: a release can exist for several
    # compilers, which round floats differently.
    release = recipe.get("release")
    if not recipe.get("scram_arch"):
        if entry.get("scram_arch") and entry.get("release") == release:
            recipe.set("scram_arch", entry["scram_arch"], "reference provenance")
        else:
            arch = record.scram_arch_for(release)
            if not arch:
                raise ValueError("No SCRAM_ARCH known for %s: add its series to SCRAM_ARCH_BY_RELEASE_SERIES "
                                 "(lib/record.py) or set scram_arch in recipe_override" % release)
            recipe.set("scram_arch", arch, "release series table")

    expected = record.image_for_arch(recipe.get("scram_arch"))
    if image and expected and image != expected:
        if override.get("image") or override.get("scram_arch"):
            recipe.notes.append("runs in %s, not %s (the OS of %s), as recipe_override asks"
                                % (image, expected, recipe.get("scram_arch")))
        else:
            raise ValueError("%s: %s (%s) needs %s, but the step was set up for %s from the record's release; "
                             "set its image or release in recipe_override"
                             % (recipe.step, release, recipe.get("scram_arch"), expected, image))

    # The config sets the record's global tag (or its own): set the one used.
    recipe.values["set_global_tag"] = recipe.get("global_tag") != record_gt
    recipe.values["record_global_tag"] = record_gt
    return recipe


def apply_override(recipe, override):
    for field in ("release", "global_tag", "scram_arch"):
        recipe.set(field, override.get(field, ""), "recipe_override")
    if override.get("config"):
        recipe.set("config", config_from_text(override["config"]), "recipe_override")


def resolve(step, meta, provenance, override, image=""):
    recipe = Recipe(step)
    step_type = STEP_TYPE[step]

    found = record_step(meta["methodology"]["description"], step_type)
    record_gt = None
    record_rel = ""
    if found:
        record_rel, record_gt, block = found
        recipe.set("release", record_rel, "record")
        recipe.set("global_tag", record_gt, "record")
        recid = re.search(r"/record/(\d+)", block)
        cmsdriver = re.search(r"<code>\s*(cmsDriver\.py\s.*?)\s*</code>", block, re.DOTALL)
        if recid:
            recipe.set("config", {"kind": "xrootd", "uri": config_record_uri(recid.group(1))},
                       "record (config record %s)" % recid.group(1))
        elif cmsdriver:
            recipe.set("config", {"kind": "cmsdriver", "command": html.unescape(cmsdriver.group(1))},
                       "record (cmsDriver command)")

    given_config = override.get("config", "")
    (name, entry), recipe.earlier = step_process(step, provenance, record_rel,
                                                 given_config if given_config.startswith("cmsDriver.py") else "")
    if provenance and not entry:
        recipe.notes.append("no %s process in the reference provenance" % name)
    source = "reference provenance" if name == step_type else "reference provenance (process %s)" % name
    recipe.set("release", entry.get("release", ""), source)
    recipe.set("global_tag", entry.get("globaltag", ""), source)

    apply_override(recipe, override)
    return finish(recipe, entry, override, image, record_gt,
                  "the record gives no %s step and the reference provenance has none" % step_type)


def resolve_prompt(meta, earlier, override, image=""):
    """The prompt reco pass before a rereco of prompt RECO, from the
    provenance's earlier reconstruction process."""
    name, entry = earlier
    recipe = Recipe("prompt")
    source = "reference provenance (process %s)" % name
    recipe.set("release", entry.get("release", ""), source)
    recipe.set("release", entry.get("job_release", ""), source + ", files holding the jobs' lumis")
    recipe.set("global_tag", entry.get("globaltag", ""), source)
    collision = (meta.get("collision_information") or {}).get("type", "")
    if collision in PROMPT_SCENARIO:
        recipe.set("config", {"kind": "promptreco",
                              "command": "RunPromptReco.py --scenario %s --reco" % PROMPT_SCENARIO[collision]},
                   "Tier-0 scenario for %s collisions" % collision)
    apply_override(recipe, override)
    return finish(recipe, entry, override, image, None,
                  "the reference's %s process (releases %s) gives none for the jobs' runs (run runs with "
                  "different releases separately)" % (name, sorted(entry_releases(entry))))


def config_from_text(text):
    """A config given as text: a cmsDriver or RunPromptReco.py command, a
    URL, an xrootd path or a workspace file."""
    if text.startswith("cmsDriver.py"):
        return {"kind": "cmsdriver", "command": text}
    if text.startswith("RunPromptReco.py"):
        return {"kind": "promptreco", "command": text}
    if text.startswith("root://"):
        return {"kind": "xrootd", "uri": text}
    if text.startswith("http"):
        return {"kind": "url", "uri": text}
    return {"kind": "workspace_file", "path": text}


def config_record_uri(recid):
    with urllib.request.urlopen(OPENDATA_API + recid, timeout=120) as resp:
        files = json.load(resp)["metadata"]["files"]
    if not files:
        raise ValueError("Configuration record %s has no files" % recid)
    return files[0]["uri"]


def save_config(recipe, out_dir):
    """Copies a config on EOS to <out_dir>/<step>_config.py, its "path"."""
    config = recipe.values["config"]
    if config["kind"] == "xrootd":
        from copy_input import copy    # needs the XRootD package
        config["path"] = os.path.join(out_dir, recipe.step + "_config.py")
        copy(config["uri"], config["path"])


def fetch_lines(step, config, release, global_tag):
    """Shell lines writing <step>_config.py in the step's CMSSW area (after cmsenv)."""
    out = step + "_config.py"
    kind = config["kind"]
    if kind == "xrootd":
        return ['cp "$WORKDIR/%s" %s' % (config["path"], out)]    # save_config's copy
    if kind == "url":
        return ['curl -sSfL -o %s "%s"' % (out, config["uri"])]
    if kind == "workspace_file":
        return ['cp "$WORKDIR/%s" %s' % (config["path"], out)]
    if kind == "promptreco":
        # The release's Tier-0 test script dumps the scenario's process as
        # RunPromptRecoCfg.py; its input LFN is replaced by the step's input.
        args = shlex.split(config["command"])[1:]
        if "--global-tag" not in args:
            args += ["--global-tag", global_tag]
        if "--lfn" not in args:
            args += ["--lfn", "file:input.root"]
        return ["python $CMSSW_RELEASE_BASE/src/Configuration/DataProcessing/test/RunPromptReco.py "
                + " ".join(shlex.quote(a) for a in args),
                "mv RunPromptRecoCfg.py %s" % out,
                # A dumped process may lack the PSets run_step sets.
                "echo 'process.maxEvents = cms.untracked.PSet(input = cms.untracked.int32(-1))' >> %s" % out,
                "echo 'if not hasattr(process, \"options\"): process.options = cms.untracked.PSet()' >> %s" % out]
    # cmsDriver: write the config under our name, without running it.
    args = shlex.split(config["command"])
    if "--python_filename" in args:
        args[args.index("--python_filename")] = "--python"
    if "--python" in args:
        del args[args.index("--python"):args.index("--python") + 2]
    if "--no_exec" not in args:
        args.append("--no_exec")
    customise = next((c for series, c in CUSTOMISE_BY_RELEASE_SERIES.items() if release.startswith(series)), None)
    if customise and "--customise" not in args:
        args += ["--customise", customise]
    # Several event contents need as many data tiers.
    if "--eventcontent" in args and "--datatier" not in args:
        contents = args[args.index("--eventcontent") + 1]
        if "," in contents:
            args += ["--datatier", contents]
    args += ["--python", out]
    return [" ".join(shlex.quote(a) for a in args)]


RUN_32BIT = '''    # 32-bit build: SCRAM and cmsRun run with a 32-bit personality (setarch,
    # or Perl's personality(PER_LINUX32) where the image has no setarch).
    run32() { if command -v setarch > /dev/null; then setarch i686 "$@"; else perl -e 'syscall(135, 8) == -1 and die "personality: $!\\n"; exec @ARGV or die "exec $ARGV[0]: $!\\n"' "$@"; fi; }
    scram() { run32 scram "$@"; }
    scramv1() { run32 scramv1 "$@"; }
    cmsRun() { run32 cmsRun "$@"; }
'''


def shell_recipe(recipe):
    v = recipe.values
    lines = fetch_lines(recipe.step, v["config"], v["release"], v["global_tag"])
    if v["set_global_tag"]:
        line = 'process.GlobalTag.globaltag = "%s"  # record said %s' % (v["global_tag"], v["record_global_tag"])
        lines.append("echo %s >> %s_config.py" % (shlex.quote(line), recipe.step))
    return "\n".join([
        "# %s recipe, generated by resolve_recipe.py from %s.json" % (recipe.step, recipe.step),
        "RELEASE=%s" % shlex.quote(v["release"]),
        "SCRAM_ARCH=%s" % shlex.quote(v["scram_arch"]),
        "GLOBAL_TAG=%s" % shlex.quote(v["global_tag"]),
        "CONFIG_FILE=%s_config.py" % recipe.step,
        "",
        "# Creates the release area and changes into its src/.",
        "setup_release() {",
        RUN_32BIT.rstrip("\n") if "_ia32_" in v["scram_arch"] else "    :",
        "    export SCRAM_ARCH",
        "    source /cvmfs/cms.cern.ch/cmsset_default.sh",
        '    scram p CMSSW "$RELEASE" && cd "$RELEASE/src/"',
        "}",
        "",
        "# Writes $CONFIG_FILE in the current directory (after cmsenv).",
        "fetch_config() {",
        "\n".join("    " + l for l in lines),
        "}",
        "",
    ])


def recipe_dict(recipe):
    v = recipe.values
    return {"step": recipe.step, "release": v["release"], "scram_arch": v["scram_arch"],
            "global_tag": v["global_tag"], "config": v["config"], "set_global_tag": v["set_global_tag"],
            "sources": recipe.sources, "notes": recipe.notes}


def report(recipe, label):
    v = recipe.values
    print("%s: %s (%s), global tag %s, config from %s" % (label, v["release"], v["scram_arch"],
                                                        v["global_tag"], recipe.sources["config"]))
    for field in ("release", "scram_arch", "global_tag"):
        print("  %-10s from %s" % (field, recipe.sources[field]))
    for note in recipe.notes:
        print("  NOTE: " + note)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("metadata")
    parser.add_argument("provenance")
    parser.add_argument("out_dir")
    parser.add_argument("steps")
    parser.add_argument("--override", default="{}")
    parser.add_argument("--images", default="{}")
    args = parser.parse_args()

    meta = json.load(open(args.metadata))
    meta = meta.get("metadata", meta)
    provenance = json.load(open(args.provenance)) if args.provenance else {}
    overrides = json.loads(args.override)
    images = json.loads(args.images)
    os.makedirs(args.out_dir, exist_ok=True)
    for step in args.steps.split(","):
        recipe = resolve(step, meta, provenance, overrides.get(step, {}), images.get(step, ""))
        save_config(recipe, args.out_dir)
        out = recipe_dict(recipe)
        passes = []
        if recipe.earlier:
            # Same job, so the same image as the step.
            prompt = resolve_prompt(meta, recipe.earlier, overrides.get("prompt", {}), images.get(step, ""))
            save_config(prompt, args.out_dir)
            out["passes"] = [recipe_dict(prompt)]
            prompt_sh = os.path.join(args.out_dir, step + "_prompt.sh")
            with open(prompt_sh, "w") as f:
                f.write(shell_recipe(prompt))
            passes.append(("prompt", prompt_sh))
            report(prompt, "%s, prompt reco pass first" % step)
        passes.append((step, os.path.join(args.out_dir, step + ".sh")))
        with open(os.path.join(args.out_dir, step + ".json"), "w") as f:
            json.dump(out, f, indent=1, sort_keys=True)
        with open(os.path.join(args.out_dir, step + ".sh"), "w") as f:
            f.write(shell_recipe(recipe))
        with open(os.path.join(args.out_dir, step + ".passes"), "w") as f:
            f.write("".join("%s %s\n" % p for p in passes))
        report(recipe, step)


if __name__ == "__main__":
    main()
