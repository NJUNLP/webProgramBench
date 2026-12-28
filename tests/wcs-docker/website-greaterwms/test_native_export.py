"""Focused contract checks for the success-only native export validator."""
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

spec = importlib.util.spec_from_file_location("site_native_export", Path(__file__).with_name("native_export.py"))
native = importlib.util.module_from_spec(spec)
spec.loader.exec_module(native)


class NativeExportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.experiment = Path(self.tmp.name) / "experiment"
        self.host = self.experiment / "exports"
        self.host.mkdir(parents=True)
        self.site_input = Path(self.tmp.name) / "input"
        self.site_input.mkdir()
        for name in native.INITIAL:
            data = b""
            (self.site_input / name).write_bytes(data)
            (self.host / name).write_bytes(data)
        for name in native.EXTRA:
            (self.host / name).write_text("native audit")
        (self.host / "endpoints.json").write_text('{"endpoints": [{"path": "/"}]}')
        (self.host / "schema.json").write_text('{"tables": [{"name": "native"}]}')
        files = {p.name: {"bytes": p.stat().st_size, "sha256": hashlib.sha256(p.read_bytes()).hexdigest()}
                 for p in self.host.iterdir() if p.name != "bundle.json"}
        (self.host / "bundle.json").write_text(json.dumps({"files": files}))
        self.result = {"export": {"service": "website/target"},
                       "copy": {"destination": str(self.host)},
                       "endpoints_file": str(self.host / "endpoints.json"),
                       "schema_file": str(self.host / "schema.json")}

    def validate(self):
        return native.validate(self.result, self.experiment, self.site_input)

    def test_success_does_not_claim_atomic_host_copy(self):
        self.assertIs(self.validate()["host_copy_transactional"], False)

    def test_wrong_service_rejected(self):
        self.result["export"]["service"] = "website/worker"
        with self.assertRaises(AssertionError):
            self.validate()

    def test_wrong_destination_rejected(self):
        self.result["copy"]["destination"] = str(self.experiment / "private-stage")
        with self.assertRaises(AssertionError):
            self.validate()

    def test_wrong_returned_path_rejected(self):
        self.result["endpoints_file"] = "wrong/endpoints.json"
        with self.assertRaises(AssertionError):
            self.validate()

    def test_changed_initial_input_rejected(self):
        (self.host / native.INITIAL[0]).write_bytes(b"changed")
        with self.assertRaises(AssertionError):
            self.validate()

    def test_incoherent_container_receipt_rejected(self):
        (self.host / "schema.json").write_text('{"tables": [{"name": "wrong"}]}')
        with self.assertRaises(AssertionError):
            self.validate()

    def test_missing_native_audit_rejected(self):
        (self.host / native.EXTRA[0]).unlink()
        with self.assertRaises(AssertionError):
            self.validate()

    def test_empty_native_document_rejected(self):
        (self.host / "endpoints.json").write_text('{"endpoints": []}')
        with self.assertRaises(AssertionError):
            self.validate()


if __name__ == "__main__":
    unittest.main()
