# Gate 3 checklist (2026-12-11)

**Status: not passed yet.** The code is complete and tested against a fake GitHub. The two checks that need the real sandbox repository have not been run.

| Gate item | Status | Evidence |
| --- | --- | --- |
| Ten scripted issues on the sandbox give the expected result | **Not done** | Local rehearsal only: 7 of 10. Silence on all 3 vague issues; right file ranked first on all 7 clear ones, 3 of them held back by the confidence threshold. |
| Redelivering every webhook creates no duplicate comment | Met against the fake GitHub; not yet on the real one | `tests/integration/test_end_to_end.py` redelivers every webhook, and sends one issue again under a new delivery ID. |
| A push updates the index (TC-07 to TC-09) | Met | `tests/integration/test_incremental_sync.py` |
| TC-01, TC-02, TC-12 to TC-16, TC-23 to TC-25 pass in CI | Met | [CI run 48807347711](https://github.com/KhwaishAg/IssueScout/actions/runs/48807347711) on commit fddc1d8; 349 tests also pass locally. |
| Every link in a posted comment opens the right lines | **Not checked on GitHub** | `tests/unit/test_comment.py` checks that links are pinned to the indexed commit with line ranges. |

## What is left, and what it needs from you

1. **Webhooks from GitHub need a public address** for this computer (a tunnel tool, which is a new dependency), or the service has to be deployed first.
2. **Code and ten issues on the sandbox repository**, opened by a person (the bot ignores bots).
3. **A Groq API key** in `.env` for the written explanations. Without it, comments list files only.
4. **Turning dry-run off** for the live part.

## Known gaps

- FR-IDX-19: an old index version is deleted at the next rebuild, not after 24 hours.
- FR-SYN-08: no daily check that the index matches the branch head. Both need a scheduler.
- Past-issue ingestion is tested against the fake GitHub only.
- The SRS disagrees with itself on retries: FR-OPS-04 says three retries (built), section 8.4 and the phase plan say a job is dead-lettered after failing three times.
