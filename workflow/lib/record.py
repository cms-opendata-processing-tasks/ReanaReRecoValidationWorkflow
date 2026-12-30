"""What an Open Data record says about its processing: the steps to rerun,
each step's release and build, its image, and its lists of validated runs.

Shared by lib/config.py (when the Snakefile is parsed) and
scripts/resolve_recipe.py (at run time). Python 3.6 compatible, standard
library only.
"""
import os
import re

# The cmsRun steps from RAW, in order, and the record's name for each.
CHAIN = ["reco", "pat", "nano"]
STEP_TYPE = {"prompt": "PROMPT", "reco": "RECO", "pat": "PAT", "nano": "NANO"}
# The steps rerun for each record tier, and how the output is compared.
STEPS_BY_TIER = {"AOD": ["reco"], "RECO": ["reco"], "NANOAOD": ["reco", "pat", "nano"]}
COMPARISON_BY_TIER = {"AOD": "aod", "RECO": "aod", "NANOAOD": "nanoaod"}

# Build each release series was produced with, when the provenance names none
# (Run 1 files don't).
SCRAM_ARCH_BY_RELEASE_SERIES = {
    "CMSSW_3_9_": "slc5_ia32_gcc434",  # 32-bit only
    "CMSSW_4_2_": "slc5_amd64_gcc434",
    "CMSSW_4_4_": "slc5_amd64_gcc434",
    "CMSSW_5_3_": "slc5_amd64_gcc462",
    "CMSSW_7_5_": "slc6_amd64_gcc491",
    "CMSSW_7_6_": "slc6_amd64_gcc493",
    "CMSSW_10_6_": "slc7_amd64_gcc700",
}

# The image a step runs in: the OS of its SCRAM arch. The official jobs may
# have run on a newer OS (2011B SingleMu 12Oct2013, an slc5 build, only
# reproduces in slc6-cms): recipe_override's "image" sets another.
IMAGE_BY_OS = {
    "slc5": "gitlab-registry.cern.ch/cms-cloud/cmssw-docker/slc5-cms",
    "slc6": "gitlab-registry.cern.ch/cms-cloud/cmssw-docker/slc6-cms",
    "slc7": "gitlab-registry.cern.ch/cms-cloud/cmssw-docker/cc7-cms",
}

# Fixed builds of those images. The registry keeps only the newest five of
# each: cc7-cms is rebuilt weekly, so its tag is gone there after about five
# weeks, and only the CVMFS copies (/cvmfs/unpacked.cern.ch), which are kept
# longer, can be fixed. slc5-cms and slc6-cms are no longer rebuilt regularly.
IMAGE_TAGS = {
    IMAGE_BY_OS["slc5"]: "2026-06-18-6f98c83e",
    IMAGE_BY_OS["slc6"]: "2026-02-12-876948c3",
}
CVMFS_IMAGE_TAGS = dict(IMAGE_TAGS, **{IMAGE_BY_OS["slc7"]: "2026-12-22-30eec76c"})

VALIDATED_RUNS_TITLE = "CMS list of validated runs"


def tier(meta):
    return meta["title"].rsplit("/", 1)[-1]


def steps_for(meta):
    """The steps rerun from RAW to make the record's tier."""
    t = tier(meta)
    if t not in STEPS_BY_TIER:
        raise ValueError("Record %s: tier %s isn't supported (only %s)"
                         % (meta.get("recid", "?"), t, ", ".join(sorted(STEPS_BY_TIER))))
    return list(STEPS_BY_TIER[t])


def comparison_for(meta):
    return COMPARISON_BY_TIER[tier(meta)]


def record_step(description, step_type):
    """(release, global tag, step block) the record's methodology text gives
    for a step, or None. Layouts:
      Run 2: <strong>Step RECO </strong><br/>Release: CMSSW_10_6_8_patch1<br/>Global tag: ...<a href="/record/N">
      Run 1: Step: RECO<br/>Release: CMSSW_5_3_7_patch5<br/>Global tag: FT_R_53_V18::All<br/><a href="/record/N">
      2010:  Step: RECO<br/>Release: ...<br/>Global tag: ...<code>cmsDriver.py reco ...</code>
    A step's block ends at the next </p>."""
    pattern = re.compile(
        r"Step:?\s*" + step_type + r"\s*(?:</strong>|<br\s*/?>).*?Release:\s*(CMSSW_[\w.]+).*?"
        r"Global tag:\s*([\w:.\-]+)(.*?)</p>", re.DOTALL)
    match = pattern.search(description or "")
    return match.groups() if match else None


def record_release(meta, step):
    found = record_step((meta.get("methodology") or {}).get("description", ""), STEP_TYPE[step])
    return found[0] if found else ""


def scram_arch_for(release):
    return next((a for series, a in SCRAM_ARCH_BY_RELEASE_SERIES.items() if release.startswith(series)), "")


def image_for_arch(arch):
    return IMAGE_BY_OS.get(arch.split("_", 1)[0], "")


def tagged_image(image, tags=IMAGE_TAGS):
    """The image with its fixed tag; as it is if it has a tag or none is fixed."""
    has_tag = ":" in image.rsplit("/", 1)[-1]
    return image if has_tag or image not in tags else image + ":" + tags[image]


def release_key(release):
    """Sortable version of a release name (CMSSW_4_4_5_patch1 > CMSSW_4_4_2_patch7)."""
    return tuple(int(n) for n in re.findall(r"\d+", release))


def linked_recids(meta):
    """Records linked from the record's abstract and notes (Run 1 records link
    their validated runs from the abstract, Run 2 ones from a note)."""
    recids = []
    for key in ("abstract", "note"):
        value = meta.get(key)
        for block in value if isinstance(value, list) else [value]:
            if isinstance(block, dict):
                for link in block.get("links") or []:
                    if link.get("recid") and str(link["recid"]) not in recids:
                        recids.append(str(link["recid"]))
    return recids


def validated_runs_files(linked):
    """The list files of the linked records that are lists of validated runs,
    as /eos/opendata paths. A record can link several (900 GeV and 7 TeV
    runs). The muon-physics lists (..._MuonPhys) are left out: they also
    accept lumis where only the muon system was good."""
    files = []
    for meta in linked:
        if not meta.get("title", "").startswith(VALIDATED_RUNS_TITLE):
            continue
        for f in meta.get("files") or []:
            path = re.sub(r"^root://[^/]+/", "", f.get("uri", ""))
            if "MuonPhys" in os.path.basename(path):
                continue
            if path.endswith((".json", ".txt")) and path not in files:
                files.append(path)
    return files
