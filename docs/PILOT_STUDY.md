# Pilot user study protocol

**Question:** Compared with reading the end of the log, does the TraceRoot report
help a developer find the failing job and step faster, and explain what is and isn't
established without over-claiming?

This study is exploratory. It informs the report format (M2 feedback in
[implementation](08-implementation.md)); it is not a release gate.

## Design

- **Participants:** 6–10 developers who use GitHub Actions. Record only a
  participant code, years of CI experience and primary language.
- **Material:** 6–8 incident families from the frozen corpus's **development**
  split, including at least two unresolved ones. Held-out cases are never shown,
  so the holdout stays unseen.
- **Conditions (within subject):** each participant sees every incident once,
  half with the TraceRoot Markdown report and half with only the last 200 log
  lines. Condition and order alternate between participants.
- **Timebox:** 4 minutes per incident. The facilitator records seconds to the
  final answer and doesn't help.

## Questions per incident

1. Which job failed first for a reason that matters (job ID)?
2. Which step number failed?
3. One-sentence likely cause, or "cannot tell".
4. Does the material establish the cause, or only what failed? (`ESTABLISHED`,
   `ONLY_WHAT_FAILED`, `UNSURE`)
5. Usefulness, 1–5.

At the end, ask two open questions: what was confusing in the report, and what
was missing.

## Running it

```powershell
python -m traceroot.eval_cli pilot-packets eval-work/corpus.json eval-work/pilot-packets.json eval-work/pilot-key.json --participants P01 P02 P03 P04 P05 P06
```

Give each participant only their own entry from `pilot-packets.json`, or print
its `material` fields. Keep `pilot-key.json` away from the facilitator during
sessions. Enter answers into the packet file, then:

```powershell
python -m traceroot.eval_cli pilot-score eval-work/pilot-packets.json eval-work/pilot-key.json
```

## What to look for

| Measure | Report condition should… |
|---|---|
| Job and step localization | be at least as accurate as log-only |
| Median seconds | be lower |
| Over-claim on unresolved incidents (answers `ESTABLISHED` when the label is unresolved) | be lower; this checks whether the report's honesty actually comes across |
| Usefulness | be higher, and the open answers should point to concrete report changes |

Cause matching in the scorer is a substring heuristic. Hand-check every cause
answer that it marks wrong. Revise the report format from what you see, then
re-run with new participants before claiming an improvement.
