import os
import re
import unittest

TPL = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   ".github", "tpl", "test.tpl.yml")


def job_block(text, job):
    """Return the lines of one top-level job in the template, from its
    `  <job>:` key up to the next line at the same 2-space indent (the next
    job key or the comment above it)."""
    lines = text.splitlines()
    start = lines.index("  %s:" % job)
    end = start + 1
    while end < len(lines) and not re.match(r"^  \S", lines[end]):
        end += 1
    return lines[start:end]


def disable_cache_problems(text):
    """Everything that would keep testdisablecache from running its VM step
    on every guest. An empty list means the job is fine."""
    block = job_block(text, "testdisablecache")
    problems = []
    for line in block:
        m = re.match(r"^\s+if:\s*(.*)$", line)
        if m and m.group(1).strip() != "failure()":
            problems.append("gate: " + line.strip())
    body = "\n".join(block)
    for want in ("disable-cache: true",
                 "sparse-checkout-cone-mode: true",
                 "echo this is a normal command"):
        if want not in body:
            problems.append("missing: " + want)
    for gone in ("{{VM_PREPARE}}", "{{VM_RUN}}", "pwd"):
        if gone in body:
            problems.append("not portable to the agent guests: " + gone)
    return problems


class DisableCacheJobTest(unittest.TestCase):
    def setUp(self):
        with open(TPL, encoding="utf-8") as f:
            self.text = f.read()

    def test_runs_on_every_guest(self):
        self.assertEqual(disable_cache_problems(self.text), [])

    def test_sync_gate_is_caught(self):
        gated = self.text.replace(
            "  testdisablecache:\n",
            "  testdisablecache:\n"
            "    if: ${{ contains('{{VM_SYNC_METHODS_MAP}}', 'rsync') }}\n", 1)
        self.assertIn(
            "gate: if: ${{ contains('{{VM_SYNC_METHODS_MAP}}', 'rsync') }}",
            disable_cache_problems(gated))

    def test_step_gate_is_caught(self):
        block = "\n".join(job_block(self.text, "testdisablecache"))
        gated_block = block.replace(
            "      id: test\n",
            "      if: ${{ contains(fromJSON('{{VM_SYNC_METHODS_MAP}}')"
            "['x86_64'], 'rsync') }}\n      id: test\n", 1)
        self.assertNotEqual(block, gated_block)
        problems = disable_cache_problems(self.text.replace(block, gated_block))
        self.assertTrue(any(p.startswith("gate: ") for p in problems), problems)

    def test_failure_only_steps_are_allowed(self):
        block = job_block(self.text, "testdisablecache")
        self.assertIn("      if: failure()", block)


class DnsServerJobTest(unittest.TestCase):
    def setUp(self):
        with open(TPL, encoding="utf-8") as f:
            self.block = job_block(f.read(), "testdnsserver")

    def test_runs_on_every_guest(self):
        gates = [line.strip() for line in self.block
                 if re.match(r"^\s+if:", line)]
        self.assertEqual(gates, ["if: failure()"] * 2)

    def test_server_lookup_and_check_use_the_same_values(self):
        body = "\n".join(self.block)
        self.assertIn('echo "DNS_SERVER=$ip" >>"$GITHUB_ENV"', body)
        self.assertIn("        dns-server: ${{ env.DNS_SERVER }}\n", body)
        self.assertIn("          ${{ env.LOOKUP }}\n", body)
        self.assertIn("        grep -i anyvm-dns /tmp/dns.log\n", body)
        lookups = re.findall(r"lookup='([^']*)'", body)
        self.assertEqual(len(lookups), 5)
        for lookup in lookups:
            self.assertIn("anyvm-dns.test", lookup)


if __name__ == "__main__":
    unittest.main()
