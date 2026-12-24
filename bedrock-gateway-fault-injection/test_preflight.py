import json
import unittest
from pathlib import Path

import preflight


class ContractValidationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = Path(__file__).with_name("fallback-test-contract.example.json")
        cls.contract = json.loads(path.read_text())

    def test_example_contract_is_valid_with_placeholders(self):
        preflight.validate(self.contract, allow_placeholders=True)

    def test_retry_statuses_are_limited_to_transient_faults(self):
        contract = json.loads(json.dumps(self.contract))
        contract["retry"]["retryable_statuses"] = [400]
        with self.assertRaises(ValueError):
            preflight.validate(contract, allow_placeholders=True)

    def test_unresolved_placeholders_are_rejected_for_live_checks(self):
        with self.assertRaises(ValueError):
            preflight.validate(self.contract, allow_placeholders=False)


if __name__ == "__main__":
    unittest.main()
