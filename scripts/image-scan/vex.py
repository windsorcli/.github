"""Read, check, and prepare the OpenVEX file of a calling repo."""

import datetime
import json
import re
import urllib.parse

STATUSES = {"not_affected", "affected", "fixed", "under_investigation"}
JUSTIFICATIONS = {
    "component_not_present",
    "vulnerable_code_not_present",
    "vulnerable_code_not_in_execute_path",
    "vulnerable_code_cannot_be_controlled_by_adversary",
    "inline_mitigations_already_exist",
}
MAX_AGE = datetime.timedelta(days=183)
DIGEST = r"sha256:[0-9a-f]{64}"


class InvalidVex(ValueError):
    pass


def timestamp(value, where):
    try:
        parsed = datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        raise InvalidVex(f"{where} is not an RFC 3339 timestamp: {value!r}")
    if parsed.tzinfo is None:
        raise InvalidVex(f"{where} has no time zone: {value!r}")
    return parsed


def image_product(product_id):
    """Split a product into (repository, digest).

    A product is an image with its digest, written as `repository@sha256:...`
    or as a `pkg:oci` purl with a `repository_url`. Return None for any other
    form.
    """
    text = urllib.parse.unquote(product_id)
    if text.startswith("pkg:oci/"):
        match = re.match(rf"pkg:oci/([^@?]+)@({DIGEST})\?(.*)$", text)
        if not match:
            return None
        name, digest, query = match.groups()
        repository = urllib.parse.parse_qs(query).get("repository_url", [""])[0].rstrip("/")
        if not repository:
            return None
        if repository.split("/")[-1] != name:
            repository = f"{repository}/{name}"
        return repository, digest
    match = re.match(rf"([^\s@?]+/[^\s@?]+)@({DIGEST})$", text)
    if not match:
        return None
    repository, digest = match.groups()
    return re.sub(r":[^/]*$", "", repository), digest


def load(path):
    """Read and check an OpenVEX document. Raise InvalidVex when it is not valid."""
    try:
        with open(path, encoding="utf-8") as handle:
            document = json.load(handle)
    except (OSError, ValueError) as error:
        raise InvalidVex(f"cannot read the file as JSON: {error}")
    validate(document)
    return document


def validate(document):
    if not isinstance(document, dict):
        raise InvalidVex("the document is not a JSON object")
    if not str(document.get("@context", "")).startswith("https://openvex.dev/ns"):
        raise InvalidVex("@context is not an OpenVEX context")
    for field in ("@id", "author"):
        if not isinstance(document.get(field), str) or not document[field]:
            raise InvalidVex(f"{field} is missing")
    if not isinstance(document.get("version"), int):
        raise InvalidVex("version is not an integer")
    timestamp(document.get("timestamp"), "timestamp")
    statements = document.get("statements")
    if not isinstance(statements, list):
        raise InvalidVex("statements is not a list")
    for number, statement in enumerate(statements):
        validate_statement(statement, f"statement {number}")


def validate_statement(statement, where):
    if not isinstance(statement, dict):
        raise InvalidVex(f"{where} is not an object")
    vulnerability = statement.get("vulnerability")
    if not isinstance(vulnerability, dict) or not (vulnerability.get("name") or vulnerability.get("@id")):
        raise InvalidVex(f"{where} names no vulnerability")
    status = statement.get("status")
    if status not in STATUSES:
        raise InvalidVex(f"{where} has an unknown status: {status!r}")
    products = statement.get("products")
    if not isinstance(products, list) or not products:
        raise InvalidVex(f"{where} has no product")
    for product in products:
        if not isinstance(product, dict) or not image_product(str(product.get("@id", ""))):
            raise InvalidVex(
                f"{where} has a product that is not an image with its digest. "
                "Use repository@sha256:<digest> or a pkg:oci purl with repository_url"
            )
    for field in ("timestamp", "last_updated"):
        if field in statement:
            timestamp(statement[field], f"{where} {field}")
    if status == "not_affected":
        if statement.get("justification") not in JUSTIFICATIONS:
            raise InvalidVex(f"{where} is not_affected and has no known justification")
        if not statement.get("impact_statement"):
            raise InvalidVex(f"{where} is not_affected and has no impact_statement")
    if status == "affected" and not statement.get("action_statement"):
        raise InvalidVex(f"{where} is affected and has no action_statement")


def for_grype(document):
    """Return a copy with each product in the purl form that Grype matches.

    Grype ignores a purl that has a `tag` qualifier, so a purl copied from a
    BOM would remove nothing.
    """
    copy = json.loads(json.dumps(document))
    for statement in copy["statements"]:
        for product in statement["products"]:
            repository, digest = image_product(product["@id"])
            name = repository.split("/")[-1]
            product["@id"] = f"pkg:oci/{name}@{digest}?repository_url={repository}"
    return copy


def names(statement):
    vulnerability = statement["vulnerability"]
    return {vulnerability.get("name") or vulnerability.get("@id"), *(vulnerability.get("aliases") or [])}


def reason(document, finding, repository, digest):
    """Return the justification and impact of the statement that covers a finding.

    Grype names the status of an applied statement and not these two.
    """
    wanted = {finding["id"], *finding.get("aliases", [])}
    for statement in reversed(document["statements"]):
        if not names(statement) & wanted:
            continue
        for product in statement["products"]:
            found_repository, found_digest = image_product(product["@id"])
            if found_digest == digest and found_repository.split("/")[-1] == repository.split("/")[-1]:
                return {
                    "justification": statement.get("justification", ""),
                    "impact": statement.get("impact_statement") or statement.get("status_notes") or "",
                }
    return {"justification": "", "impact": ""}


def stale(document, now):
    """Return the statements that are older than six months."""
    old = []
    for statement in document["statements"]:
        value = statement.get("last_updated") or statement.get("timestamp") or document["timestamp"]
        if now - timestamp(value, "timestamp") > MAX_AGE:
            old.append((statement, value))
    return old
