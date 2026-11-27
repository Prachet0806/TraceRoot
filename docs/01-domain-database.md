# 01 — Domain and database contract

**Status:** P0 identity and snapshot contract specified; physical SQL and migrations pending.  
**Applies to:** [v1.2 overview](../TraceRoot-Engineering-Plan-v1.2.md)

## Identity and ownership

| Entity | Identity | Owner | Rule |
|---|---|---|---|
| Repository | Internal opaque ID; unique numeric GitHub repository ID | GitHub integration | Current installation and tenant association is checked on every access |
| RunAttempt | Unique `(repository_id, github_run_id, attempt_number)` | Execution history | GitHub execution facts are immutable snapshots; reruns create attempts |
| JobExecution | Unique `(run_attempt_id, github_job_id)` | Execution history | The attempt-specific jobs API supplies the job ID |
| EvidenceVersion | Internal ID plus immutable canonical content hash | Evidence | Spans point to one version; deletion tombstones content |
| FailureObservation/Cluster | Internal IDs | Evidence/Correlation | Fingerprints are versioned matching attributes |
| CorrelatedGroup | Internal ID plus membership revision | Correlation | Split/merge creates successors with lineage |
| Issue | Repository-scoped internal ID | Knowledge | Candidate recurrence is not a confirmed shared cause |
| TestIdentity | Repository-scoped normalized identity and algorithm version | Execution history | Rename and parametrization matches require explicit mapping |
| AnalysisSnapshot | Internal immutable ID | Diagnosis | Exact input set for a publication |
| Diagnosis | `(correlated_group_id, revision_number)` | Diagnosis | One sealed snapshot per revision |

Use composite tenant/repository foreign keys or a checked publication transaction for relationships that cross module tables. UUID foreign keys alone cannot prove tenant isolation. Persist an audit event for each merge, split, reassignment, publication and deletion invalidation.

## AnalysisSnapshot

An `AnalysisSnapshot` is a sealed, immutable input manifest. It contains `snapshot_id`, `repository_id`, `run_attempt_id`, `group_id`, `group_revision`, `created_at`, `sealed_at`, `manifest_hash`, `verification_rule_version`, `grouping_version`, `parser_versions`, `redaction_versions`, and immutable `seal_status = SEALED`. Its **current validity** is derived from append-only invalidation events, not by mutating the manifest. Build it in one transaction with these typed children:

| Child | Required reference |
|---|---|
| `SnapshotCluster` | Cluster ID, cluster version, membership mapping IDs |
| `SnapshotEvidence` | Evidence version ID, canonical hash, source-lineage root, lifecycle state at sealing |
| `SnapshotBaseline` | Failed job ID, immutable baseline-selection revision ID or explicit no-baseline decision |
| `SnapshotComparison` | Comparison-result ID and algorithm version, or explicit unavailable reason |
| `SnapshotCompleteness` | Domain, status, reason, source snapshot IDs |
| `SnapshotClaim` | Claim ID and display order; each claim belongs to this snapshot only |

The manifest hash is computed over a canonical, sorted representation of these references and versions; it is an integrity check, not a substitute for foreign keys. `Diagnosis.snapshot_id` is unique and non-null at publication. A `Claim` and its typed evidence links become immutable on sealing and are never reused across diagnosis revisions. Repeated wording creates a new claim row referencing its own snapshot. Evidence links target an `EvidenceVersion` and exact span or structured-field locator. The publisher rejects unresolved links and foreign-repository references.

New evidence, a changed baseline, new comparison, group membership revision or verification-rule change creates a **new** snapshot and Diagnosis revision. It cannot update a sealed snapshot. A baseline may be selected provisionally before publication; changing it after publication requires a new diagnosis revision if any published claim depended on that comparison. The old revision remains historically readable with its input IDs.

If evidence is redacted again or deleted, retain an ID/hash/tombstone but remove retrievable sensitive content, append an `INVALIDATED_BY_DELETION` event for dependent snapshots, and make current report views show citation unavailable and claim validity requiring re-evaluation. Do not silently rewrite a past claim or serve a stale cached report. Privacy deletion may remove even tombstone fields when required by policy; the audit record then contains only permissible non-content metadata.

### Snapshot acceptance cases

1. Publish with baseline A, then select B: old Diagnosis still resolves A; new Diagnosis references B and has a new snapshot ID.
2. Reprocess a cluster into two groups: old group revision and Diagnosis stay readable; successor groups reference lineage and receive new snapshots. Neither inherits the old causal claim automatically.
3. Delete a cited log: span retrieval returns `EVIDENCE_DELETED`; the current report flags the affected claim as invalidated. The sealed manifest remains stable subject to the retention policy.
4. Attempt to link evidence from another repository: the publication transaction fails and emits no Diagnosis.

## Group and Issue transitions

Group membership is a within-attempt hypothesis. A split or merge creates successor groups, lineage edges and a new analysis revision. Do not mutate the published member set. `IssueClusterMapping` has `CANDIDATE`, `CONFIRMED`, or `REJECTED` review state and a matching-rule version. A new group/cluster may propose an Issue link; it does not inherit the Issue's previous cause or memory. A split group triggers review of each mapped Issue candidate. An Issue split or merge is an audited human operation that preserves predecessor IDs and historical mappings. Existing diagnoses do not change; new occurrences use the latest reviewed mapping.

**Counterexample:** Group G contains clusters A, B and C, initially linked to Issue X. Evidence later separates C. Create successor G1(A,B) and G2(C). Keep X's historical mapping to the old occurrence, mark G1→X and G2→X as candidates, and require review before either becomes a confirmed recurrence. Never copy X's cause into G2's diagnosis.

## Unified test-outcome read contract

`get_test_outcomes(job_execution_id)` returns a stream of records with `test_identity_id`, `observed_status`, `retry_index | UNKNOWN`, `observed_at`, `source_evidence_version_id`, `parser_capabilities`, and `completeness`. It also returns job-level totals and a coverage state. The implementation may combine failure rows and compressed pass manifests, but callers see one typed contract. Absence from a pass manifest means `UNKNOWN` unless that manifest is explicitly complete for the job. `XFAILED`, `XPASSED`, and retry counts are exposed only when the source format encodes them.

**Counterexample:** A passing test is absent from a truncated JUnit artifact. The query returns `UNKNOWN`, never `SKIPPED` or `PASSED`. Two manifests for different attempts cannot be unioned into a single job's outcome set.

## Physical design work still required

Produce an ERD, actual SQL constraints, transaction isolation choice, index budget, migration order and tenant-isolation tests before treating this as a database specification. The P0 migration needs Repository, RunAttempt, JobExecution, EvidenceVersion/Span, observation/cluster, pipeline job/outbox choice, and report snapshot/Diagnosis. Issue and memory tables wait for P3.
