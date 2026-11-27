import sys
import types
import unittest
from pathlib import Path


if sys.platform == "win32":
    # The production agent is Linux-only; a tiny import stub lets the
    # platform-independent lgn parser tests run in the Windows workspace.
    sys.modules.setdefault("pwd", types.ModuleType("pwd"))

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "agent"))

from gpu_observer_agent import parse_lgn_status  # noqa: E402


class AgentNetworkLoginTests(unittest.TestCase):
    def test_logged_in_users_are_parsed_for_both_protocols(self):
        result = parse_lgn_status(
            "Example login script v5\n"
            "IPv4 user: example-user-v4\n"
            "IPv6 user: example-user-v6\n"
        )
        self.assertEqual(result["ipv4_user"], "example-user-v4")
        self.assertEqual(result["ipv6_user"], "example-user-v6")

    def test_no_user_is_normalized_to_none(self):
        result = parse_lgn_status(
            "Example login script v6\nIPv4 user: no user\nIPv6 user: no user\n"
        )
        self.assertIsNone(result["ipv4_user"])
        self.assertIsNone(result["ipv6_user"])

    def test_missing_protocol_is_not_treated_as_logged_out(self):
        with self.assertRaisesRegex(ValueError, "IPv6"):
            parse_lgn_status("IPv4 user: no user\n")


if __name__ == "__main__":
    unittest.main()
