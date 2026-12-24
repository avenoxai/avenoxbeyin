# Pull requests #1853 to #1881: handover, review not finished

Stopped on request; another maintainer session has taken these over.
**No pull request here has a verdict.** Nothing is merged, there are no corrections of ours, and there are no `replies/<number>.md` files, because no review was completed.

Base used: `7e09dcaa` (`maint/train-20261224h`). That branch has moved since.

## Reviewed

None.

## Started: diff read, and the PR's own changed test modules run on Python 3.13 on Linux

"Fails without" means the PR's test files on the base code. "Passes with" means the PR merged alone onto the base.

| PR | Without the fix | With the fix |
| --- | --- | --- |
| #1854 | fails | passes |
| #1856 | fails | passes |
| #1858 | fails | passes |
| #1860 | fails (new feature) | passes |
| #1862 | fails, see note 1 | passes |
| #1865 | fails | passes |
| #1868 | fails | passes |
| #1869 | passes, as expected: only unused names are removed | passes |
| #1870 | fails | passes |
| #1871 | fails (new feature); its test diff was only partly read | passes |
| #1875 | fails | passes |
| #1877 | fails, see note 1 | passes |
| #1879 | fails | passes |
| #1881 | fails | passes |

## Diff read only, no test run

- #1853, #1855, #1863
- #1864: the end of the diff was not read
- #1872: conflicts with the base in one paragraph of `docs/v3/MARKDOWN.md`; the code merges by itself. #1851 and this PR each add text there, and both additions need to stay.

## Notes

1. #1862 and #1877 also fail one test each that is not about their change (`test_yaml_null_and_list_values_respect_record_validation`, `test_moc_follows_project_fields_visibility_and_trust`). Those test files are older than the base, which is the likely cause but was not checked. Both pass once merged.
2. Not done for any of them: attempts to break the change, including the points to look at closest (secret filter #1881, state paths with update and rollback #1853 and #1872, privacy marks #1862, Codex settings #1865, search hint #1863, `[kaydetme]` #1858), and whether #1860 and #1871 help an ordinary user.
3. Not run: the full suite, Python 3.11, Windows, macOS.
4. Issue #1876 has a comment by ElectronCountNet that offers a "fix" as an obfuscated PowerShell download-and-run line. It is unrelated to the bug and looks like malware bait. It was not run. The owner may want to remove and report it.
