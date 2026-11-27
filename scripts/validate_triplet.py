#!/usr/bin/env python3
"""Fail-closed, read-only parity gate for scoped Skill/Drive/GitHub snapshots.

This script never contacts remote providers. Input files MUST come from separate,
authenticated connector readbacks; a self-authored receipt is not live proof.
The three excluded domains are locked for this release and are not inspected.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

LOCKED_EXCLUSIONS = frozenset(("leads", "vacatures", "google-ads"))
ALIASES = {
    "leads": ("project-leads", "leads", "leadscanner", "raidleadassist", "project leads"),
    "vacatures": ("vacature", "vacatures", "vacature-search", "vacature-engine", "vacancy", "vacature-register"),
    "google-ads": ("google-ads", "google_ads", "googleads", "google ads", "google-ads-operator", "project-google-ads", "project google ads"),
}
HEX64 = re.compile(r"^[0-9a-f]{64}$")
HEX40 = re.compile(r"^[0-9a-f]{40}$")


def domain_of(value: Any) -> str | None:
    """Classify only explicit identifiers, not arbitrary prose or partial substrings."""
    if not isinstance(value, str):
        return None
    value = value.strip().lower()
    tokens = re.split(r"[/\\\s]+", value) + [part.strip() for part in re.split(r"[/\\]+", value)]
    for domain, names in ALIASES.items():
        if value in names or any(token in names for token in tokens):
            return domain
    return None


def is_excluded(value: Any, excluded: set[str] | frozenset[str]) -> bool:
    """Match locked aliases and explicit additional domains, before filesystem access."""
    if not isinstance(value, str):
        return False
    if domain_of(value) in excluded:
        return True
    parts = {part.strip().lower() for part in re.split(r"[/\\]+", value)}
    return any(domain in parts or "project-" + domain in parts for domain in excluded)


def safe_file(root: Path, relative: Any) -> Path:
    if not isinstance(relative, str) or not relative.strip() or "\\" in relative:
        raise ValueError("INVALID_PATH")
    rel = Path(relative)
    if rel.is_absolute() or any(part in ("..", ".") for part in rel.parts):
        raise ValueError("INVALID_PATH")
    path = root / rel
    if any(item.is_symlink() for item in (path, *path.parents) if item != root and root in item.parents):
        raise ValueError("SYMLINK_NOT_ALLOWED")
    if not path.resolve().is_relative_to(root.resolve()):
        raise ValueError("PATH_OUTSIDE_ROOT")
    if not path.is_file():
        raise ValueError("MISSING_FILE")
    return path


def verified_file(root: Path, location: Any, expected: Any) -> str | None:
    if not isinstance(expected, str) or not HEX64.fullmatch(expected):
        return "INVALID_SHA256"
    try:
        path = safe_file(root, location)
    except ValueError as exc:
        return str(exc)
    observed = hashlib.sha256(path.read_bytes()).hexdigest()
    return None if observed == expected else "SHA256_MISMATCH"


def manifest_fields(path: Path) -> dict[str, str]:
    data = path.read_text(encoding="utf-8-sig")
    if path.name.endswith(".json"):
        m = json.loads(data)
        if not isinstance(m, dict):
            raise ValueError("INVALID_MANIFEST")
        return {k: m.get(k) for k in ("project_id", "owner_skill", "root_folder_id", "source_set_version")}
    result: dict[str, str] = {}
    for key, pattern in {
        "project_id": r"^\s*-\s*Project ID:\s*`?([^`\r\n]+)`?\s*$",
        "owner_skill": r"^\s*-\s*Owner skill:\s*`?([^`\r\n]+)`?\s*$",
        "root_folder_id": r"^\s*-\s*Root folder ID:\s*`?([^`\r\n]+)`?\s*$",
        "source_set_version": r"^\s*-\s*Source-set version:\s*`?([^`\r\n]+)`?\s*$",
    }.items():
        match = re.search(pattern, data, re.IGNORECASE | re.MULTILINE)
        if match:
            result[key] = match.group(1).strip()
    return result


def parse_instant(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return dt if dt.tzinfo else None
    except ValueError:
        return None


def validate_receipt(receipt: Any, root: Path, exclude: set[str] | None = None,
                     *, as_of: datetime | None = None, max_age_days: int = 7) -> dict[str, Any]:
    """Return proof status; do not alter filesystem, secrets, or external state."""
    excluded = LOCKED_EXCLUSIONS | {value.strip().lower() for value in (exclude or ()) if value.strip()}
    now = as_of or datetime.now(timezone.utc)
    blockers: list[dict[str, str]] = []
    not_run: list[dict[str, str]] = []
    excluded_projects: list[str] = []
    checked: list[str] = []
    seen: set[str] = set()

    def block(project: str, code: str) -> None:
        blockers.append({"project": project, "code": code})

    if not isinstance(receipt, dict) or receipt.get("schema_version") != "1.0":
        return {"status": "BLOCKED", "checked": [], "excluded": [],
                "blockers": [{"project": "_receipt", "code": "INVALID_SCHEMA"}], "not_run": []}
    projects = receipt.get("projects")
    if not isinstance(projects, list) or not projects:
        return {"status": "BLOCKED", "checked": [], "excluded": [],
                "blockers": [{"project": "_receipt", "code": "MISSING_PROJECTS"}], "not_run": []}
    for project in projects:
        if not isinstance(project, dict):
            block("_receipt", "INVALID_PROJECT_RECORD")
            continue
        pid = project.get("project_id")
        if not isinstance(pid, str) or not pid:
            block("_receipt", "INVALID_PROJECT_ID")
            continue
        # This boundary MUST precede any file access, even on a malformed record.
        if is_excluded(pid, excluded) or is_excluded(project.get("owner_skill"), excluded):
            excluded_projects.append(pid)
            continue
        if pid in seen:
            block(pid, "DUPLICATE_PROJECT")
            continue
        seen.add(pid)
        checked.append(pid)
        registry = project.get("registry") or {}
        skill = project.get("skill") or {}
        drive = project.get("drive") or {}
        github = project.get("github") or {}
        if any(not isinstance(v, dict) for v in (registry, skill, drive, github)):
            block(pid, "MALFORMED_LAYER")
            continue
        # The manifest is a prerequisite for all source-inventory checks. A
        # mixed-scope receipt must stop here, before hashing, parsing, or opening
        # any files for this project. NOT_RUN cannot satisfy the parity gate.
        manifest_location = drive.get("manifest_path")
        if is_excluded(manifest_location, excluded):
            not_run.append({"project": pid, "code": "EXCLUDED_NO_TOUCH:" + str(manifest_location)})
            continue
        owner = project.get("owner_skill")
        for field in ("project_id", "owner_skill", "root_folder_id", "source_set_version"):
            canonical = pid if field == "project_id" else owner if field == "owner_skill" else registry.get(field)
            if not canonical or registry.get(field) != canonical or drive.get(field) != canonical:
                block(pid, "LAYER_DRIFT:" + field)
        if registry.get("manifest_file_id") != drive.get("manifest_file_id") or not drive.get("manifest_file_id"):
            block(pid, "MANIFEST_ID_DRIFT")

        acl = drive.get("acl")
        if not isinstance(acl, dict) or acl.get("verified") is not True:
            block(pid, "ACL_NOT_VERIFIED")
        else:
            perms = acl.get("permissions")
            if not isinstance(perms, list) or not perms:
                block(pid, "ACL_PERMISSIONS_MISSING")
            elif any(not isinstance(p, dict) or not isinstance(p.get("type"), str) or not p["type"].strip()
                     or not isinstance(p.get("role"), str) or not p["role"].strip() for p in perms):
                block(pid, "ACL_PERMISSION_INVALID")
            elif any(p.get("type") == "anyone" and p.get("role") in {"writer", "owner", "organizer", "fileOrganizer"}
                     for p in perms if isinstance(p, dict)):
                block(pid, "PUBLIC_WRITE_FORBIDDEN")
        readback = project.get("readback")
        if readback is None:
            readback = {}
        elif not isinstance(readback, dict):
            block(pid, "MALFORMED_READBACK")
            readback = {}
        for label in ("drive", "github"):
            observed = parse_instant(readback.get(label + "_at"))
            if observed is None:
                block(pid, "MISSING_LIVE_RECEIPT:" + label)
            elif observed > now or (now - observed).total_seconds() > max_age_days * 86400:
                block(pid, "STALE_OR_FUTURE_RECEIPT:" + label)

        for layer, data, path_key, sha_key in (
            ("skill", skill, "entrypoint_path", "sha256"),
            ("drive", drive, "manifest_path", "manifest_sha256"),
        ):
            loc = data.get(path_key)
            if is_excluded(loc, excluded):
                not_run.append({"project": pid, "code": "EXCLUDED_NO_TOUCH:" + str(loc)})
                continue
            issue = verified_file(root, loc, data.get(sha_key))
            if issue:
                block(pid, layer.upper() + "_" + issue)
        try:
            manifest = manifest_fields(safe_file(root, drive.get("manifest_path")))
            for k in ("project_id", "owner_skill", "root_folder_id", "source_set_version"):
                if manifest.get(k) != drive.get(k):
                    block(pid, "MANIFEST_CONTENT_DRIFT:" + k)
        except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as err:
            block(pid, "MANIFEST_UNREADABLE:" + type(err).__name__)

        sources = drive.get("active_sources")
        if not isinstance(sources, list):
            block(pid, "SOURCE_LIST_MISSING")
        else:
            # A source omitted from the receipt cannot silently pass the gate.
            try:
                raw_path = safe_file(root, drive.get("manifest_path"))
                manifest_text = raw_path.read_text(encoding="utf-8-sig")
                if raw_path.name.endswith(".json"):
                    manifest_json = json.loads(manifest_text)
                    if not isinstance(manifest_json, dict):
                        raise ValueError("INVALID_MANIFEST")
                    manifest_active = manifest_json.get("active_sources")
                    if not isinstance(manifest_active, list):
                        block(pid, "MANIFEST_ACTIVE_INVENTORY_MISSING")
                    else:
                        canonical_sources = {
                            (str(x.get("path")), str(x.get("sha256")), str(x.get("drive_file_id", "")))
                            for x in manifest_active if isinstance(x, dict)
                        }
                        receipt_sources = {
                            (str(Path(str(x.get("local_path"))).relative_to(Path(drive["manifest_path"]).parent)),
                             str(x.get("sha256")), str(x.get("drive_file_id", "")))
                            for x in sources if isinstance(x, dict)
                        }
                        if len(canonical_sources) != len(manifest_active) or len(receipt_sources) != len(sources):
                            block(pid, "DUPLICATE_SOURCE_DECLARATION")
                        if {(p, h) for p, h, _ in canonical_sources} != {(p, h) for p, h, _ in receipt_sources}:
                            block(pid, "SOURCE_INVENTORY_DRIFT")
                        # Not every legacy manifest has a Drive source ID. When it does,
                        # its exact ID is authoritative; the receipt must not substitute one.
                        canonical_ids = {p: fid for p, _, fid in canonical_sources if fid}
                        if any(canonical_ids.get(p) and canonical_ids[p] != fid
                               for p, _, fid in receipt_sources):
                            block(pid, "SOURCE_FILE_ID_DRIFT")
                else:
                    for x in sources:
                        if isinstance(x, dict) and (
                            Path(str(x.get("local_path"))).name not in manifest_text
                            or str(x.get("sha256")) not in manifest_text
                        ):
                            block(pid, "MARKDOWN_SOURCE_INVENTORY_UNVERIFIED")
            except (ValueError, UnicodeDecodeError, json.JSONDecodeError, KeyError) as err:
                block(pid, "SOURCE_INVENTORY_UNREADABLE:" + type(err).__name__)
            for s in sources:
                if not isinstance(s, dict):
                    block(pid, "INVALID_SOURCE")
                    continue
                loc = s.get("local_path")
                if is_excluded(loc, excluded):
                    not_run.append({"project": pid, "code": "EXCLUDED_NO_TOUCH:" + str(loc)})
                    continue
                if not s.get("drive_file_id"):
                    block(pid, "SOURCE_ID_MISSING")
                issue = verified_file(root, loc, s.get("sha256"))
                if issue:
                    block(pid, "SOURCE_" + issue + ":" + str(loc))
        repo = github.get("repository")
        if not isinstance(repo, str) or not repo.startswith("Yolol100/"):
            block(pid, "GITHUB_REPO_MISSING")
        if is_excluded(repo, excluded):
            not_run.append({"project": pid, "code": "EXCLUDED_NO_TOUCH:" + str(repo)})
        else:
            if not HEX40.fullmatch(str(github.get("commit_sha", ""))):
                block(pid, "GITHUB_COMMIT_NOT_PINNED")
            files = github.get("files")
            if not isinstance(files, list) or not files:
                block(pid, "GITHUB_REQUIRED_FILES_MISSING")
            else:
                for item in files:
                    if not isinstance(item, dict):
                        block(pid, "INVALID_REPO_FILE_RECORD")
                        continue
                    loc = item.get("local_path")
                    if is_excluded(loc, excluded):
                        not_run.append({"project": pid, "code": "EXCLUDED_NO_TOUCH:" + str(loc)})
                        continue
                    issue = verified_file(root, loc, item.get("sha256"))
                    if issue:
                        block(pid, "GITHUB_" + issue + ":" + str(loc))
    if not checked and not blockers:
        # Entire receipt was outside scope. Never report PASS for zero work.
        not_run.append({"project": "_scope", "code": "ALL_PROJECTS_EXCLUDED"})
    status = "BLOCKED" if blockers else "NOT_RUN" if not_run else "PASS"
    return {"status": status, "checked": checked, "excluded": excluded_projects,
            "blockers": blockers, "not_run": not_run,
            "evidence_level": "offline-connector-receipt-only"}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path, help="Authenticated snapshot receipt JSON")
    parser.add_argument("--root", required=True, type=Path, help="Read-only local snapshot base")
    parser.add_argument("--exclude", default="leads,vacatures,google-ads",
                        help="Additional excluded domains. Mandatory exclusions cannot be removed.")
    parser.add_argument("--as-of", help="Deterministic ISO-8601 validation instant")
    parser.add_argument("--max-age-days", type=int, default=7)
    args = parser.parse_args(argv)
    now = parse_instant(args.as_of) if args.as_of else None
    if args.as_of and now is None:
        parser.error("--as-of must be offset-aware ISO-8601")
    if args.max_age_days < 0:
        parser.error("--max-age-days must be nonnegative")
    try:
        receipt = json.loads(args.input.read_text(encoding="utf-8"))
    except (OSError, ValueError) as err:
        print(json.dumps({"status": "BLOCKED", "code": "INVALID_INPUT", "error": str(err)}))
        return 2
    result = validate_receipt(receipt, args.root, set(filter(None, args.exclude.split(","))),
                              as_of=now, max_age_days=args.max_age_days)
    print(json.dumps(result, indent=2, ensure_ascii=True))
    return {"PASS": 0, "BLOCKED": 2, "NOT_RUN": 3}[result["status"]]


if __name__ == "__main__":
    sys.exit(main())
