#!/usr/bin/env python3
"""Scan the images of each given ref of a blueprint repo with Grype.

Writes a report per ref and `findings.json` to the output directory. It scans
only the images that the blueprint adds, and counts the images of its parent
blueprints as left out. It keeps the findings out of the log and the job
summary. Exits with status 1 when an image of a BOM was not scanned, after the
report is written.
"""

import argparse
import concurrent.futures
import datetime
import gzip
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

import findings as finding_rules
import registry
import report
import vex

VEX_PATH = os.path.join("security", "vex.openvex.json")
RATE_LIMITED = re.compile(r"toomanyrequests|429|rate limit", re.IGNORECASE)
PERMANENT = re.compile(r"manifest unknown|name unknown|unauthorized|denied|no child with platform|mismatched platform", re.IGNORECASE)


class MissingGraph(ValueError):
    """The BOM has a parent blueprint and no graph entry for it."""


def log(message):
    print(message, flush=True)


def run(command, **options):
    return subprocess.run(command, check=True, capture_output=True, text=True, **options)


def failure(stderr):
    """Return the line of Grype's error output that says why a scan failed.

    Grype tries several image sources and names the registry one among them.
    """
    lines = [line.strip(" -") for line in (stderr or "").splitlines() if line.strip()]
    registry_line = next((line for line in lines if line.startswith("oci-registry:")), None)
    return (registry_line or (lines[-1] if lines else ""))[:300]


def parse_refs(text):
    refs = []
    for line in text.replace(",", "\n").splitlines():
        ref = line.strip()
        if not ref:
            continue
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/+-]*", ref) or ".." in ref:
            raise SystemExit(f"Not a valid ref: {ref!r}")
        if ref not in refs:
            refs.append(ref)
    if not refs:
        raise SystemExit("Give at least one ref.")
    return refs


def resolve(repo, ref):
    for candidate in (f"refs/remotes/origin/{ref}", f"refs/tags/{ref}", ref):
        try:
            return run(["git", "-C", repo, "rev-parse", "--verify", "--quiet", f"{candidate}^{{commit}}"]).stdout.strip()
        except subprocess.CalledProcessError:
            continue
    raise SystemExit(f"Ref not found in the repo: {ref}")


def read_bom(repo, commit, work, args):
    """Check out a commit and return its BOM bytes and its OpenVEX document."""
    tree = os.path.join(work, f"tree-{commit}")
    if not os.path.isdir(tree):
        run(["git", "-C", repo, "worktree", "add", "--detach", tree, commit])
    run(["windsor", "init"] + ([args.context] if args.context else []), cwd=tree)
    command = ["windsor", "show", "artifacts", "-o", "cyclonedx"]
    if args.all_artifacts == "true":
        command.append("--all")
    bom = run(command, cwd=tree).stdout.encode()
    path = args.vex or os.path.join(tree, VEX_PATH)
    document = None
    if os.path.exists(path):
        try:
            document = vex.load(path)
        except vex.InvalidVex as error:
            name = args.vex or f"{VEX_PATH} at {commit}"
            raise SystemExit(f"{name} is not valid OpenVEX: {error}")
    return bom, document


# sha256_of returns the SHA-256 hash of a BOM component, or an empty string when it has none.
def sha256_of(component):
    return next((h["content"] for h in component.get("hashes") or [] if h.get("alg") == "SHA-256"), "")


# parent_images returns the parent blueprints of a BOM and the bom-refs of the images that they pull.
# A parent is a data component. Its images are the ones the dependencies graph reaches from it, through
# its own parents too, so the counts of two parents can overlap. Raises MissingGraph when the graph
# has no entry for a parent.
def parent_images(document):
    components = document.get("components") or []
    containers = {c.get("bom-ref") for c in components if c.get("type") == "container"} - {None}
    graph = {d.get("ref"): d.get("dependsOn") or [] for d in document.get("dependencies") or []}
    parents, inherited = [], set()
    for component in components:
        if component.get("type") != "data":
            continue
        name = component.get("name", "")
        if component.get("bom-ref") not in graph:
            raise MissingGraph(f"the dependencies graph has no entry for the parent blueprint {name!r}")
        reached, queue = set(), [component["bom-ref"]]
        while queue:
            for target in graph.get(queue.pop(), []):
                if target not in reached:
                    reached.add(target)
                    queue.append(target)
        images = reached & containers
        inherited |= images
        digest = sha256_of(component)
        parents.append(
            {
                "name": name,
                "tag": component.get("version", ""),
                "digest": f"sha256:{digest}" if digest else "",
                "images": len(images),
            }
        )
    return parents, inherited


# bom_images returns the images that the blueprint adds, and what it inherits: the number of images
# left out and each parent blueprint.
def bom_images(bom):
    document = json.loads(bom)
    parents, inherited = parent_images(document)
    images = []
    for component in document.get("components") or []:
        if component.get("type") != "container" or component.get("bom-ref") in inherited:
            continue
        name, tag = component.get("name", ""), component.get("version", "")
        digest = sha256_of(component)
        reference = f"{name}:{tag}" if tag and not tag.startswith("sha256:") else name
        if digest:
            reference += f"@sha256:{digest}"
        elif tag.startswith("sha256:"):
            reference += f"@{tag}"
        images.append({"image": reference, "name": name, "tag": tag})
    return images, {"images": len(inherited), "parents": parents}


class Scanner:
    def __init__(self, work, attempts=3):
        self.work = work
        self.attempts = attempts
        self.cache = {}
        self.empty = os.path.join(work, "empty")
        os.makedirs(self.empty, exist_ok=True)
        self.environment = dict(os.environ, GRYPE_DB_AUTO_UPDATE="false", GRYPE_CHECK_FOR_APP_UPDATE="false")

    def scan(self, reference, vex_file):
        """Scan one image. Return (result, error message).

        Grype runs in an empty directory so that a config file in the calling
        repo cannot hide findings.
        """
        name = hashlib.sha256(f"{reference}\n{vex_file}".encode()).hexdigest()
        output = os.path.join(self.work, f"{name}.json")
        command = ["grype", f"registry:{reference}", "--platform", "linux/amd64", "-o", "json", "--file", output]
        if vex_file:
            command += ["--vex", vex_file]
        for attempt in range(1, self.attempts + 1):
            try:
                run(command, cwd=self.empty, env=self.environment, timeout=900)
                with open(output, "rb") as source:
                    data = source.read()
                with gzip.open(output + ".gz", "wb") as target:
                    target.write(data)
                os.remove(output)
                parsed = json.loads(data)
                return {
                    "findings": finding_rules.parse(parsed),
                    "vexRemoved": finding_rules.vex_removed(parsed),
                    "dbBuilt": (((parsed.get("descriptor") or {}).get("db") or {}).get("status") or {}).get("built", ""),
                    "digest": next(
                        (d.split("@")[-1] for d in ((parsed.get("source") or {}).get("target") or {}).get("repoDigests") or []),
                        "",
                    ),
                    "raw": output + ".gz",
                }, None
            except subprocess.TimeoutExpired:
                message = "the scan took more than 15 minutes"
                break
            except subprocess.CalledProcessError as error:
                message = failure(error.stderr) or f"grype exited with status {error.returncode}"
                if PERMANENT.search(error.stderr or ""):
                    break
                if attempt < self.attempts:
                    time.sleep(120 * attempt if RATE_LIMITED.search(error.stderr or "") else 10 * attempt)
        return None, message

    def scan_all(self, jobs, concurrency):
        """Scan each (reference, VEX file) pair that is not in the cache."""
        jobs = [job for job in dict.fromkeys(jobs) if job not in self.cache]
        with concurrent.futures.ThreadPoolExecutor(concurrency) as pool:
            futures = {pool.submit(self.scan, *job): job for job in jobs}
            for number, future in enumerate(concurrent.futures.as_completed(futures), 1):
                job = futures[future]
                self.cache[job] = future.result()
                error = self.cache[job][1]
                log(f"[{number}/{len(jobs)}] {job[0]}" + (f": NOT SCANNED: {error}" if error else ""))


def add_newer_tags(scanner, refs, concurrency):
    """Scan the newer tags of each image that has a finding at the limit."""
    tag_lists = {}
    wanted = []
    for ref in refs:
        for image in ref["images"]:
            if image.get("error") or not any(map(finding_rules.at_limit, image["findings"].values())):
                continue
            if image["name"] not in tag_lists:
                try:
                    tag_lists[image["name"]] = (registry.list_tags(image["name"]), None)
                except Exception as error:
                    tag_lists[image["name"]] = ([], f"{type(error).__name__}: {error}"[:200])
            tags, problem = tag_lists[image["name"]]
            if problem:
                image["newerError"] = problem
                continue
            for tag in registry.newer_tags(image["tag"], tags):
                wanted.append((image, tag, (f"{image['name']}:{tag}", ref["vexFile"])))
    log(f"Scanning {len({job for *_, job in wanted})} newer tags.")
    scanner.scan_all([job for *_, job in wanted], concurrency)
    for image, tag, job in wanted:
        result, error = scanner.cache[job]
        entry = {"tag": tag, "error": error} if error else {"tag": tag, "findings": result["findings"]}
        image.setdefault("newer", []).append(entry)


def findings_document(refs, scan_date, grype_version):
    """Build `findings.json`.

    `findings` holds the findings at the limit only. `severityTotals` counts
    every finding of each ref. `inherited` names the parent blueprints of each ref
    and counts the images left out because of them.
    """
    rows = {}
    for ref in refs:
        for image in ref["images"]:
            if image.get("error"):
                continue
            for key, finding in image["findings"].items():
                if not finding_rules.at_limit(finding):
                    continue
                row = rows.setdefault(
                    (image["name"], image["tag"], *key),
                    {
                        "image": image["name"],
                        "tag": image["tag"],
                        "id": finding["id"],
                        "package": finding["package"],
                        "severity": finding["severity"],
                        "kev": finding["kev"],
                        "fix": sorted(finding["fix"]),
                        "removedBy": [],
                        "refs": [],
                    },
                )
                if ref["ref"] not in row["refs"]:
                    row["refs"].append(ref["ref"])
                for newer in image.get("newer") or []:
                    if not newer.get("error") and key not in newer["findings"] and newer["tag"] not in row["removedBy"]:
                        row["removedBy"].append(newer["tag"])
    not_scanned = sorted({image["image"] for ref in refs for image in ref["images"] if image.get("error")})
    return {
        "scanDate": scan_date,
        "grypeVersion": grype_version,
        "dbBuilt": next((ref["dbBuilt"] for ref in refs if ref["dbBuilt"]), ""),
        "refs": [ref["ref"] for ref in refs],
        "notScanned": not_scanned,
        "inherited": {ref["ref"]: ref["inherited"] for ref in refs},
        "severityTotals": {ref["ref"]: finding_rules.severity_totals(ref["images"]) for ref in refs},
        "findings": [rows[key] for key in sorted(rows)],
    }


def write_raw(path, images):
    """Write the full Grype output of each image as one compressed JSON file."""
    with gzip.open(path, "wt", encoding="utf-8") as target:
        target.write('{"images":[')
        for number, image in enumerate(i for i in images if not i.get("error")):
            target.write("," if number else "")
            target.write('{"image":' + json.dumps(image["image"]) + ',"grype":')
            with gzip.open(image["raw"], "rt", encoding="utf-8") as source:
                shutil.copyfileobj(source, target)
            target.write("}")
        target.write("]}")


def directory_name(ref):
    return re.sub(r"[^A-Za-z0-9._-]", "-", ref)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--refs", required=True, help="Refs of the repo, one per line or comma separated.")
    parser.add_argument("--repo", default=".", help="Path of the blueprint repo, with full history.")
    parser.add_argument("--out", required=True, help="Directory for the reports.")
    parser.add_argument(
        "--vex",
        default="",
        help="OpenVEX file for every ref, in place of the file of each ref. A missing file means no statement.",
    )
    parser.add_argument("--context", default="", help="Context for `windsor init`.")
    parser.add_argument("--all-artifacts", choices=["true", "false"], default="true")
    parser.add_argument("--concurrency", type=int, default=4)
    args = parser.parse_args(argv)

    now = datetime.datetime.now(datetime.timezone.utc)
    scan_date = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    grype_version = json.loads(run(["grype", "version", "-o", "json"]).stdout)["version"]
    repo = os.path.abspath(args.repo)
    out = os.path.abspath(args.out)
    os.makedirs(out, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="image-scan-") as work:
        refs = []
        try:
            for name in parse_refs(args.refs):
                commit = resolve(repo, name)
                bom, document = read_bom(repo, commit, work, args)
                try:
                    images, inherited = bom_images(bom)
                except MissingGraph as error:
                    raise SystemExit(f"Cannot tell which images of {name} are inherited: {error}.")
                vex_file = ""
                if document:
                    prepared = json.dumps(vex.for_grype(document), sort_keys=True).encode()
                    vex_file = os.path.join(work, f"vex-{hashlib.sha256(prepared).hexdigest()}.json")
                    with open(vex_file, "wb") as target:
                        target.write(prepared)
                refs.append(
                    {
                        "ref": name,
                        "commit": commit,
                        "bomDigest": hashlib.sha256(bom).hexdigest(),
                        "scanDate": scan_date,
                        "grypeVersion": grype_version,
                        "vex": document,
                        "vexFile": vex_file,
                        "stale": vex.stale(document, now) if document else [],
                        "images": images,
                        "inherited": inherited,
                    }
                )
        finally:
            for name in os.listdir(work):
                if name.startswith("tree-"):
                    subprocess.run(["git", "-C", repo, "worktree", "remove", "--force", os.path.join(work, name)], capture_output=True)

        for ref in refs:
            if not ref["images"] and not ref["inherited"]["images"]:
                raise SystemExit(f"The BOM of {ref['ref']} has no container images.")
        run(["grype", "db", "update"])
        scanner = Scanner(work)
        scanner.scan_all([(i["image"], r["vexFile"]) for r in refs for i in r["images"]], args.concurrency)
        for ref in refs:
            for image in ref["images"]:
                result, error = scanner.cache[(image["image"], ref["vexFile"])]
                if error:
                    image["error"] = error
                    continue
                image.update(result)
                image["vexRemoved"] = {
                    key: dict(value, **vex.reason(ref["vex"], value, image["name"], result["digest"]))
                    for key, value in result["vexRemoved"].items()
                }
            ref["dbBuilt"] = next((i["dbBuilt"] for i in ref["images"] if i.get("dbBuilt")), "")
        add_newer_tags(scanner, refs, args.concurrency)

        for ref in refs:
            target = os.path.join(out, directory_name(ref["ref"]))
            os.makedirs(target, exist_ok=True)
            text = report.render(ref)
            with open(os.path.join(target, "vulnerability-report.md"), "w", encoding="utf-8") as handle:
                handle.write(text)
            write_raw(os.path.join(target, "vulnerability-report.json.gz"), ref["images"])
            if ref["vex"]:
                with open(os.path.join(target, "vex.openvex.json"), "w", encoding="utf-8") as handle:
                    json.dump(ref["vex"], handle, indent=2)

    document = findings_document(refs, scan_date, grype_version)
    with open(os.path.join(out, "findings.json"), "w", encoding="utf-8") as handle:
        json.dump(document, handle, indent=2)
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as handle:
            handle.write("report=true\n")
    if document["notScanned"]:
        log(f"{len(document['notScanned'])} images were not scanned.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
