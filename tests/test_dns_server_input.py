import os
import shutil
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from action_harness import ROOT, run_action


@unittest.skipUnless(shutil.which("node"), "needs node")
class DnsServerInputTest(unittest.TestCase):
    def run_action(self, dns_server=""):
        """Return the arguments of the anyvm.py call."""
        return run_action({"dns-server": dns_server})[-1]

    def servers(self, value):
        args = self.run_action(dns_server=value)
        return [args[i + 1] for i, a in enumerate(args) if a == "--dns-server"]

    def test_not_set(self):
        self.assertNotIn("--dns-server", self.run_action())
        self.assertEqual(self.servers(" \n,"), [])

    def test_one_server(self):
        self.assertEqual(self.servers("1.1.1.1"), ["1.1.1.1"])

    def test_one_server_per_line_in_order(self):
        self.assertEqual(self.servers("8.8.8.8\n1.1.1.1\n"), ["8.8.8.8", "1.1.1.1"])

    def test_servers_on_one_line(self):
        self.assertEqual(self.servers("1.1.1.1, 8.8.8.8  9.9.9.9"),
                         ["1.1.1.1", "8.8.8.8", "9.9.9.9"])

    def test_declared_in_action_yml(self):
        with open(os.path.join(ROOT, "action.yml"), encoding="utf-8") as f:
            self.assertIn("\n  dns-server:\n", f.read())


if __name__ == "__main__":
    unittest.main()
