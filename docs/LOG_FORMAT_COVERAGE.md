# CI log observation coverage

TraceRoot parses redacted GitHub Actions job logs into factual observations with
one-based line citations. The parser does not infer a root cause from a matching
error string. Extraction runs only on jobs with a `failure` conclusion. An
observation alone leaves the report `INCONCLUSIVE`; separate mechanism rules can
add a claim (see [what it can diagnose](../README.md#what-it-can-diagnose)). Input logs are limited to 2 MB per job.

| Ecosystem | Recognized output |
| --- | --- |
| Python | Standard and chained tracebacks, direct syntax errors, `compileall` errors, pytest `FAILED`/`ERROR` summaries and progress, pytest collection errors, unittest `FAIL`/`ERROR` headers, pip resolution/build errors, Ruff-style lint diagnostics, mypy error diagnostics |
| TypeScript | `tsc` file/line diagnostics and bare `error TS####` lines, Next `Type error:` build diagnostics, ESLint file/rule and parser errors |
| JavaScript | npm error codes and missing scripts, ESLint file/rule and parser errors, Jest/Vitest failed test files, Playwright line/project failure headers, Node exception plus JavaScript stack frame, Webpack/Turbopack build errors, module resolution errors from Webpack/Vite/Rollup/esbuild |

GitHub timestamp prefixes and ANSI color codes are ignored during matching;
citations still address the original stored lines. A tool may print an error
before a later successful retry, so an observation means the text appeared,
not that it was the final reason the job failed. The job conclusion is recorded
separately. Warnings, runner exit codes, and unknown formats do not become
failure observations by themselves.

These are supported **output formats**, not complete coverage of every Python,
TypeScript, or JavaScript tool. Custom reporters and tools need explicit fixtures
and a parser version change before they are advertised. JUnit XML is a separate,
language-independent job submission path; GitHub log collection does not
automatically fetch JUnit files.

`PARSER_VERSION` identifies the extraction rules and fingerprints. Existing
published reports remain immutable when the parser changes; collecting the same
attempt again does not silently reparse it. A new analysis revision is required
to reprocess historical evidence under a new parser version.
