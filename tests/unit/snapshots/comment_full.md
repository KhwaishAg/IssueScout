<!-- issuescout:abc123 -->
### Where to start

Places worth investigating. None of them is a confirmed cause.

1. `src/retry.py`: May ignore the maximum delay.
   Look at [`compute_backoff`](https://github.com/owner/name/blob/0123456789abcdef0123456789abcdef01234567/src/retry.py#L10-L24), [`Retry.sleep`](https://github.com/owner/name/blob/0123456789abcdef0123456789abcdef01234567/src/retry.py#L40-L51)
2. `src/session.py`
   Look at [`send_request`](https://github.com/owner/name/blob/0123456789abcdef0123456789abcdef01234567/src/session.py#L3-L9)

### Similar past issues

- [#12](https://github.com/owner/name/issues/12) Retry waits too long (fixed by [#15](https://github.com/owner/name/pull/15))
- [#7](https://github.com/owner/name/issues/7) Timeout ignored

### Starting point (hypothesis)

Check compute_backoff first. It may not read max_delay.

---
<sub>Confidence: high · Code as of [`0123456`](https://github.com/owner/name/commit/0123456789abcdef0123456789abcdef01234567) · Was this useful? React with 👍 or 👎.</sub>
