import unittest

from scripts.check_pr_metadata import check_metadata, conventional_title


class MetadataGuardTests(unittest.TestCase):
    def test_commit_title_syntax(self):
        for title in ("fix: correct parsing", "feat(api)!: change response", "docs(公告): 更新说明"):
            self.assertTrue(conventional_title(title))
        for title in ("Fix parsing", "fix:", "fix: \nbody", "fix(scope):"):
            self.assertFalse(conventional_title(title))

    def test_no_assistance_and_disclosed_assistance_pass(self):
        prefix = "## Summary\nFix parsing.\n## Validation\nRan parser tests.\n## AI assistance\n"
        for assistance in ("None", "**Models and tools:** Unknown (via Codex)\n**What each model helped with:** Parser fix.\n**How the output was checked:** See Validation."):
            with self.subTest(assistance=assistance):
                self.assertEqual(check_metadata("fix(parser): handle empty input", prefix + assistance), [])

    def test_each_required_field_rejects_its_absence(self):
        body = "## Summary\nFix parsing.\n## Validation\nRan tests.\n## AI assistance\n**Models and tools:** Unknown (via Codex)\n**What each model helped with:** Parser fix.\n**How the output was checked:** Tests."
        for value in ("Fix parsing.", "Ran tests.", "Unknown (via Codex)", "Parser fix.", "Tests."):
            with self.subTest(value=value):
                self.assertTrue(check_metadata("fix: parsing", body.replace(value, "")))
        self.assertTrue(check_metadata("Fix parsing", body))
        self.assertTrue(check_metadata("fix: parsing", "<!-- " + body + " -->"))


if __name__ == "__main__":
    unittest.main()
