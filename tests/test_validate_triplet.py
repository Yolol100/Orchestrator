import hashlib
import json
import sys
import tempfile
import unittest
from copy import deepcopy
from unittest.mock import patch
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from validate_triplet import domain_of, validate_receipt

AT = datetime(2026, 11, 23, 12, tzinfo=timezone.utc)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class TripletValidatorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = self.root = Path(self.temp.name)
        for loc in ("skills/seo/SKILL.md", "drive/seo/policy.md", "repos/seochecker/README.md"):
            p = root / loc
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(loc + "\n", encoding="utf-8")
        policy_sha = sha(root / "drive/seo/policy.md")
        self.manifest_path = root / "drive/seo/PROJECT-MANIFEST.json"
        self.manifest_path.write_text(json.dumps({
            "project_id": "project-seo", "owner_skill": "seo", "root_folder_id": "folder123",
            "source_set_version": "v1", "active_sources": [{"path": "policy.md", "sha256": policy_sha, "drive_file_id": "policy1"}]
        }), encoding="utf-8")
        self.receipt = {
            "schema_version": "1.0", "projects": [{
                "project_id": "project-seo", "owner_skill": "seo",
                "registry": {"project_id": "project-seo", "owner_skill": "seo",
                             "root_folder_id": "folder123", "source_set_version": "v1",
                             "manifest_file_id": "drive123"},
                "skill": {"entrypoint_path": "skills/seo/SKILL.md",
                          "sha256": sha(root / "skills/seo/SKILL.md")},
                "drive": {"project_id": "project-seo", "owner_skill": "seo",
                          "root_folder_id": "folder123", "source_set_version": "v1",
                          "manifest_file_id": "drive123",
                          "manifest_path": "drive/seo/PROJECT-MANIFEST.json",
                          "manifest_sha256": sha(self.manifest_path),
                          "acl": {"verified": True, "permissions": [{"type": "user", "role": "owner"}]},
                          "active_sources": [{"local_path": "drive/seo/policy.md",
                                              "drive_file_id": "policy1", "sha256": policy_sha}]},
                "github": {"repository": "Yolol100/seochecker", "commit_sha": "a" * 40,
                           "files": [{"local_path": "repos/seochecker/README.md",
                                      "sha256": sha(root / "repos/seochecker/README.md")}]},
                "readback": {"drive_at": "2026-11-23T11:00:00Z", "github_at": "2026-11-23T11:00:00Z"},
            }]
        }

    def check(self, receipt=None, exclude=None):
        return validate_receipt(receipt or self.receipt, self.root, exclude,
                                as_of=AT)

    def test_all_valid(self):
        self.assertEqual(self.check()["status"], "PASS")

    def test_source_drift(self):
        p = self.receipt["projects"][0]
        p["drive"]["source_set_version"] = "v2"
        self.assertIn("LAYER_DRIFT:source_set_version", self.codes())

    def test_manifest_content_drift(self):
        self.manifest_path.write_text(self.manifest_path.read_text().replace('"v1"', '"v2"'))
        self.assertTrue(any("MANIFEST_" in c for c in self.codes()))

    def test_missing_file(self):
        (self.root / "repos/seochecker/README.md").unlink()
        self.assertTrue(any(c.startswith("GITHUB_MISSING_FILE") for c in self.codes()))

    def test_file_hash_tamper(self):
        (self.root / "drive/seo/policy.md").write_text("tampered")
        self.assertTrue(any(c.startswith("SOURCE_SHA256_MISMATCH") for c in self.codes()))

    def test_public_write_acl(self):
        self.receipt["projects"][0]["drive"]["acl"]["permissions"] = [{"type": "anyone", "role": "writer"}]
        self.assertIn("PUBLIC_WRITE_FORBIDDEN", self.codes())

    def test_malformed_acl_permission_fails_closed(self):
        for permissions in ([None], [{}], [{"type": "user"}], [{"type": "user", "role": ""}]):
            with self.subTest(permissions=permissions):
                self.receipt["projects"][0]["drive"]["acl"]["permissions"] = permissions
                self.assertIn("ACL_PERMISSION_INVALID", self.codes())

    def test_acl_not_verified(self):
        self.receipt["projects"][0]["drive"]["acl"]["verified"] = False
        self.assertIn("ACL_NOT_VERIFIED", self.codes())

    def test_non_object_json_manifest_fails_closed(self):
        drive = self.receipt["projects"][0]["drive"]
        for value in ([], None, "invalid", 17, True):
            with self.subTest(value=value):
                self.manifest_path.write_text(json.dumps(value), encoding="utf-8")
                drive["manifest_sha256"] = sha(self.manifest_path)
                self.assertIn("MANIFEST_UNREADABLE:ValueError", self.codes())

    def test_non_object_readback_fails_closed(self):
        project = self.receipt["projects"][0]
        for value in (["invalid"], "invalid", 17, True, []):
            with self.subTest(value=value):
                project["readback"] = value
                self.assertIn("MALFORMED_READBACK", self.codes())

    def test_missing_receipt(self):
        del self.receipt["projects"][0]["readback"]["github_at"]
        self.assertIn("MISSING_LIVE_RECEIPT:github", self.codes())

    def test_stale_receipt(self):
        self.receipt["projects"][0]["readback"]["drive_at"] = "2026-01-01T00:00:00Z"
        self.assertIn("STALE_OR_FUTURE_RECEIPT:drive", self.codes())

    def test_duplicate_project(self):
        self.receipt["projects"].append(deepcopy(self.receipt["projects"][0]))
        self.assertIn("DUPLICATE_PROJECT", self.codes())

    def test_excluded_do_not_touch(self):
        for domain, pid in (("leads", "project-leads"), ("vacatures", "vacature-search"),
                            ("google-ads", "project-google-ads")):
            self.receipt["projects"].append({"project_id": pid, "owner_skill": domain,
                                             "drive": {"manifest_path": "/never/open/secret"}})
        result = self.check()
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(len(result["excluded"]), 3)
        self.assertEqual(result["checked"], ["project-seo"])

    def test_excluded_manifest_never_accessed(self):
        drive = self.receipt["projects"][0]["drive"]
        for loc in ("drive/leads/PROJECT-MANIFEST.json",
                    "drive/vacatures/PROJECT-MANIFEST.json",
                    "drive/google-ads/PROJECT-MANIFEST.json",
                    "drive/Project Google Ads/PROJECT-MANIFEST.json",
                    "drive/design/PROJECT-MANIFEST.json"):
            with self.subTest(loc=loc):
                forbidden = self.root / loc
                forbidden.parent.mkdir(parents=True, exist_ok=True)
                forbidden.write_text("synthetic excluded data", encoding="utf-8")
                drive["manifest_path"] = loc
                drive["manifest_sha256"] = sha(forbidden)
                for exists in (True, False):
                    with self.subTest(exists=exists):
                        if not exists:
                            forbidden.unlink()
                        import validate_triplet as validator
                        with patch.object(validator, "safe_file", wraps=validator.safe_file) as access:
                            result = self.check(exclude={"design"})
                        self.assertNotIn(loc, [call.args[1] for call in access.call_args_list])
                        self.assertEqual(result["status"], "NOT_RUN")
                        self.assertIn("EXCLUDED_NO_TOUCH:" + loc,
                                      [x["code"] for x in result["not_run"]])

    def test_valid_manifest_after_excluded_manifest(self):
        excluded = deepcopy(self.receipt["projects"][0])
        excluded["project_id"] = "project-design"
        excluded["owner_skill"] = "design"
        excluded["drive"]["manifest_path"] = "drive/leads/PROJECT-MANIFEST.json"
        self.receipt["projects"].insert(0, excluded)
        result = self.check()
        self.assertEqual(result["status"], "NOT_RUN")
        self.assertIn("project-seo", result["checked"])
        self.assertFalse(result["blockers"])

    def test_only_excluded_is_not_pass(self):
        self.receipt["projects"] = [{"project_id": "project-leads"}]
        self.assertEqual(self.check()["status"], "NOT_RUN")

    def test_owner_conflict(self):
        self.receipt["projects"][0]["registry"]["owner_skill"] = "design"
        self.assertIn("LAYER_DRIFT:owner_skill", self.codes())

    def test_path_traversal(self):
        self.receipt["projects"][0]["skill"]["entrypoint_path"] = "../../etc/passwd"
        self.assertIn("SKILL_INVALID_PATH", self.codes())

    def test_sha_claim_invalid(self):
        self.receipt["projects"][0]["github"]["files"][0]["sha256"] = "fake"
        self.assertTrue(any(c.startswith("GITHUB_INVALID_SHA256") for c in self.codes()))

    def test_source_id_drift_against_manifest(self):
        self.receipt["projects"][0]["drive"]["active_sources"][0]["drive_file_id"] = "other"
        self.assertIn("SOURCE_FILE_ID_DRIFT", self.codes())

    def test_duplicate_source_inventory(self):
        a = self.receipt["projects"][0]["drive"]["active_sources"]
        a.append(deepcopy(a[0]))
        self.assertIn("DUPLICATE_SOURCE_DECLARATION", self.codes())

    def test_source_inventory_omission(self):
        self.receipt["projects"][0]["drive"]["active_sources"] = []
        self.assertIn("SOURCE_INVENTORY_DRIFT", self.codes())

    def test_source_id_missing(self):
        self.receipt["projects"][0]["drive"]["active_sources"][0]["drive_file_id"] = ""
        self.assertIn("SOURCE_ID_MISSING", self.codes())

    def test_locked_domain_classification(self):
        self.assertEqual(domain_of("Yolol100/Leadscanner"), "leads")
        self.assertEqual(domain_of("Yolol100/vacature-engine"), "vacatures")
        self.assertEqual(domain_of("project-google-ads"), "google-ads")
        self.assertIsNone(domain_of("project-seo"))

    def codes(self):
        result = self.check()
        self.assertEqual(result["status"], "BLOCKED")
        return [x["code"] for x in result["blockers"]]


if __name__ == "__main__":
    unittest.main()
