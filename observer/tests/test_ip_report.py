import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

from ip_report import IPReportError, is_stale, parse_ip_report  # noqa: E402


class IPReportTests(unittest.TestCase):
    def test_ipv4_mapped_ipv6_is_normalized(self):
        result = parse_ip_report(
            [{
                "hostName": "gpu-node-1",
                "iPv4": None,
                "iPv6": "::ffff:10.0.0.20",
                "lastEchoTime": "2026-09-07T03:37:30.7406227",
            }],
            allowed_hostnames={"gpu-node-1"},
        )
        self.assertEqual(result["gpu-node-1"]["address"], "10.0.0.20")

    def test_unknown_hosts_are_ignored(self):
        result = parse_ip_report(
            [{
                "hostName": "UNKNOWN",
                "iPv4": "10.0.0.21",
                "lastEchoTime": "2026-09-07T03:37:30Z",
            }],
            allowed_hostnames={"gpu-node-1"},
        )
        self.assertEqual(result, {})

    def test_public_address_is_rejected(self):
        with self.assertRaisesRegex(IPReportError, "outside allowed internal networks"):
            parse_ip_report(
                [{
                    "hostName": "gpu-node-1",
                    "iPv4": "8.8.8.8",
                    "lastEchoTime": "2026-09-07T03:37:30Z",
                }],
                allowed_hostnames={"gpu-node-1"},
            )

    def test_stale_and_future_timestamps_are_rejected_by_policy(self):
        now = datetime(2026, 9, 7, 4, 0, tzinfo=timezone.utc)
        self.assertTrue(is_stale(
            {"last_echo_time": now - timedelta(seconds=901)}, 900, now
        ))
        self.assertFalse(is_stale(
            {"last_echo_time": now - timedelta(seconds=899)}, 900, now
        ))
        self.assertTrue(is_stale(
            {"last_echo_time": now + timedelta(seconds=301)}, 900, now
        ))


if __name__ == "__main__":
    unittest.main()
