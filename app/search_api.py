"""Public ticket fields and response projection for the read-only search API."""
from fastapi import HTTPException

# Shared ticket fields on assessments and child tickets. Never publish raw Works attributes.
TICKET_FIELDS = dict.fromkeys("""
    key url summary status status_kind closed type priority assignee reporter project labels
    fix_versions created updated affects_versions product_code product_codes product_names
    component vulnerability_ids package package_version resolution triage cvss_initial
    cvss_revised description
""".split())
ISSUE_FIELDS = {
    **TICKET_FIELDS,
    "qg": dict.fromkeys("passed is_szi rule reason open_count critical_count total".split()),
    "children": {**TICKET_FIELDS, "blocking": None},
}


def field_paths(schema, prefix=""):
    for name, nested in schema.items():
        path = prefix + name
        yield path
        if nested:
            yield from field_paths(nested, path + ".")


ALLOWED = set(field_paths(ISSUE_FIELDS))


def parse_fields(value):
    if value is None:
        return set()
    fields = {field.strip() for field in value.split(",")}
    if not fields <= ALLOWED:
        raise HTTPException(422, "Unknown ticket field: " + ", ".join(sorted(fields - ALLOWED)))
    return fields


def project(row, include, exclude, schema=ISSUE_FIELDS, prefix=""):
    result = {}
    for name, nested in schema.items():
        path = prefix + name
        if name not in row or path in exclude:
            continue
        selected = not include or path in include
        if not selected and not any(field.startswith(path + ".") for field in include):
            continue
        value = row[name]
        if nested and value is not None:
            selection = set() if selected else include
            if isinstance(value, list):
                value = [project(item, selection, exclude, nested, path + ".") for item in value]
            else:
                value = project(value, selection, exclude, nested, path + ".")
        result[name] = value
    return result
