# Gate 3 checklist (2026-12-11)

**Status: not passed yet.** The code is complete and tested against a fake GitHub. The two checks that need the real sandbox repository have not been run.

| Gate item | Status | Evidence |
| --- | --- | --- |
| Ten scripted issues on the sandbox give the expected result | **Not met** | Dry run on the real sandbox code: 7 of 10. Silence on all 3 vague issues; right file ranked first on all 7 clear ones, 3 of them held back by the confidence threshold. The webhooks were built locally, no issues were opened on GitHub and nothing was posted. |
| Redelivering every webhook creates no duplicate comment | Met against the fake GitHub; one real event checked | `tests/integration/test_end_to_end.py` redelivers every webhook, and sends one issue again under a new delivery ID. On the real GitHub, one `issues` delivery resent twice through a tunnel: the first was accepted (ignored, a bot opened it), the second answered `duplicate`. |
| A push updates the index (TC-07 to TC-09) | Met | `tests/integration/test_incremental_sync.py` |
| TC-01, TC-02, TC-12 to TC-16, TC-23 to TC-25 pass in CI | Met | [CI run 48807347711](https://github.com/KhwaishAg/IssueScout/actions/runs/48807347711) on commit fddc1d8; 349 tests also pass locally. |
| Every link in a posted comment opens the right lines | Checked in dry run; not yet in a posted comment | All 29 links in the dry-run comments point at existing lines of the sandbox on GitHub, at the indexed commit. |

## What is left, and what it needs from you

1. **Ten issues on the sandbox repository**, opened by a person (the bot ignores bots). The sample code is already there.
2. **A Groq API key** in `.env` for the written explanations. Without it, comments list files only.
3. **Turning dry-run off** for the live part.

GitHub's webhooks now reach this computer through a Cloudflare quick tunnel. Its address changes each time it starts, so the app's webhook URL has to be set again then.

## Known gaps

- FR-IDX-19: an old index version is deleted at the next rebuild, not after 24 hours.
- FR-SYN-08: no daily check that the index matches the branch head. Both need a scheduler.
- Past-issue ingestion is tested against the fake GitHub only.
- The SRS disagrees with itself on retries: FR-OPS-04 says three retries (built), section 8.4 and the phase plan say a job is dead-lettered after failing three times.
