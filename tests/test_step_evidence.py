from __future__ import annotations

import unittest

from traceroot.step_evidence import link_failed_step


def step(command: str, diagnostic: str, end: str = "##[error]Process completed with exit code 1.") -> str:
    return f"##[group]Run {command}\n    env: example\n##[endgroup]\n{diagnostic}\n{end}\n"


class StepEvidenceTests(unittest.TestCase):
    def test_links_annotated_output_to_same_step_terminal_marker(self):
        for terminal in ("##[error]Process completed with exit code 7.",
                         "##[end-action id=some.action;outcome=failure;conclusion=failure]"):
            with self.subTest(terminal=terminal):
                log = step("validate settings", "::error file=config.yml::The region must be set.", terminal)
                linked = link_failed_step(log)
                self.assertEqual((linked.start, linked.diagnostic_start, linked.terminal), (1, 4, 5))
                self.assertEqual(linked.command, "validate settings")

    def test_withholds_a_message_the_step_carried_on_after(self):
        noise = "".join(f"PASS suite {i}\n" for i in range(6))
        self.assertIsNotNone(link_failed_step(step("npm test", "error: The region must be set.\nPASS suite 0")))
        self.assertIsNone(link_failed_step(step("npm test", "error: The region must be set.\n" + noise + "2 failed")))

    def test_withholds_diagnosis_for_opaque_or_competing_signals(self):
        opaque = step("download data", "##[error]Unexpected HTTP 504")
        clear = step("validate metadata", "##[error]The size must be below 10 MB.")
        negative = (
            opaque,
            clear + step("other check", "##[error]The region must be set."),
            clear.replace("##[endgroup]\n##[error]The size", "##[error]The size").replace("10 MB.\n",
                                                                                       "10 MB.\n##[endgroup]\n"),
            clear.replace("##[error]Process completed with exit code 1.", "Cleanup complete"),
            clear.replace("##[error]Process completed", "##[group]Run another command\n##[endgroup]\n"
                                                       "##[error]Process completed"),
            clear.replace("10 MB.\n", "10 MB.\nerror: The region must be set.\n"),
        )
        for log in negative:
            with self.subTest(log=log):
                self.assertIsNone(link_failed_step(log))
