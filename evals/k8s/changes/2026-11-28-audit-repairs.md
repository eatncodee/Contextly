# Golden set changes

One line per change: `id | what | why`. Fix numbers refer to the repair brief.

## golden_fixed.jsonl

- A-015 | evidence | fix1: feature-state line is unique on the page, kept; added same-section sentence naming the feature (ephemeral containers)
- A-016 | evidence | fix1: feature-state line is unique on the page, kept; added same-section sentence naming the feature (TTL-after-finished controller)
- A-017 | evidence | fix1: feature-state line is unique on the page, kept; added same-section sentence naming the feature (CronJob .spec.timeZone)
- A-018 | evidence | fix1: feature-state line is unique on the page, kept; added same-section sentence naming the feature (pod-deletion-cost annotation)
- B-015 | evidence | fix1: feature-state line is unique on the page, kept; added same-section sentence naming the feature (.spec.schedulingGates)
- B-016 | evidence | fix1: feature-state line is unique on the page, kept; added same-section sentence naming the feature (PID limiting)
- B-017 | evidence | fix1: feature-state line is unique on the page, kept; added same-section sentence naming the feature (Immutable Secrets and ConfigMaps)
- C-015 | evidence | fix1: feature-state line is unique on the page, kept; added same-section sentence naming the feature (Pod Security admission controller)
- D-016 | evidence | fix1: feature-state line is unique on the page, kept; added same-section sentence naming the feature (storage capacity tracking)
- D-017 | evidence | fix1: feature-state line is unique on the page, kept; added same-section sentence naming the feature (generic ephemeral volumes)
- D-018 | evidence | fix1: feature-state line is unique on the page, kept; added same-section sentence naming the feature (system component traces)
- D-019 | evidence | fix1: feature-state line is unique on the page, kept; added same-section sentence naming the feature (contextual logging)
- D-019 | answer | fix5: dropped ContextualLogging feature-gate default, not in evidence
- B-018 | evidence | fix1/fix3: old quote shared 12 contiguous tokens with the identical nodeTaintsPolicy note (threshold 8); new 7-token quote requires exact match and is the head of the same line that states GA in 1.33
- A-011 | alternatives | fix2: dns-pod-service.md repeats the identical setHostnameAsFQDN 64-character sentence
- D-022 | alternatives | fix2: dynamic-provisioning.md states the same multiple-default rule (is-default-class on more than one StorageClass)
- C-028 | alternatives | fix2: security-checklist.md AppArmor section states enforcing blocks access vs complain only reports (single-line span of that sentence)
- C-003 | evidence | fix3: egress sibling sentence matched 8 contiguous tokens (threshold 8); dropping "By default," leaves max shared run 6 < 8
- C-025 | evidence | fix3: both quotes shared the 8-token prefix "if dual-stack is not enabled or supported" and each matched the other policy line; kept only the distinct outcome clauses
- D-028 | evidence | fix3: second quote was a near-duplicate of the first (7 shared tokens); replaced with the distinct generic-volume fact
- D-028 | answer | fix5: dropped "that support them", not in evidence
- B-010 | evidence | fix3: old quote straddled two sentences (5+5 tokens, threshold 8) so no single-sentence chunk matched; new quote is the range clause only
- B-010 | answer | fix5: dropped reserved-for-system-classes clause, no longer in evidence
- C-024 | evidence | fix3: second quote straddled "API server." and the answering sentence; now exactly the answering sentence (8 tokens, exact match)
- A-030 | replaced | fix4: duplicated A-001 evidence; new multi-hop/hard question on StatefulSet PVC retention (default Retain + whenScaled scope)
- A-008 | answer | fix5: dropped "VPA is a Custom Resource Definition" (previous sentence)
- A-011 | answer | fix5: dropped Pending/ContainerCreating status (next sentence)
- A-020 | answer | fix5: dropped event/error-message clause (next sentence)
- A-022 | answer | fix5: dropped "recreates them from the reverted template" (next sentence)
- A-026 | answer | fix5: dropped claim that InPlaceOrRecreate falls back to eviction (not stated in evidence)
- A-032 | answer | fix5: dropped field name maxUnavailable (previous sentence, not in quote)
- B-002 | answer | fix5: dropped minCount / none-bound clause (next sentence)
- B-003 | answer | fix5: dropped request-guidance and CEL selection claims (not in evidence)
- B-004 | answer | fix5: dropped virtual allocations / pagefile / paging claims (next sentence)
- B-005 | answer | fix5: dropped "populated by the kubelet at startup" (not in evidence)
- B-006 | answer | fix5: dropped cpuset cgroup enforcement (next sentence)
- B-012 | answer | fix5: dropped clear-allocation/reschedule and configurability claims (not in quote)
- B-014 | answer | fix5: dropped "unless you explicitly set it below 5" and shrink-with-size claim (not in evidence)
- B-019 | answer | fix5: dropped retry-later and API-rate-limiting claims (later sentences)
- B-024 | answer | fix5: dropped "unless the ResourceClaim tolerates the taint" (not in evidence)
- B-025 | answer | fix5: dropped "tries to avoid but not guaranteed" (next sentence)
- B-027 | answer | fix5: dropped "hard limit", "reactively", "may exceed briefly" (not in evidence)
- B-028 | answer | fix5: dropped "each must target a disjoint set of nodes" (not in evidence)
- B-029 | answer | fix5: dropped "kubectl drain uses API-initiated eviction" (not in evidence)
- C-005 | answer | fix5: dropped "access must be granted explicitly" (not in evidence)
- C-006 | answer | fix5: dropped update/patch verbs, resourceclaims/status, and typical grantees (not in quote)
- C-007 | answer | fix5: dropped metadata synchronization controller (next sentence)
- C-008 | answer | fix5: dropped "software extension", "manage an application", control-loop claims (not in evidence)
- C-012 | answer | fix5: dropped static band start/end addresses (separate lines)
- C-018 | answer | fix5: dropped "container runtime loads the CNI plugins" (not in evidence)
- C-020 | answer | fix5: dropped "both features on different Services" (not in evidence)
- C-021 | answer | fix5: dropped "watch for its socket being deleted" (later sentence)
- C-022 | answer | fix5: dropped "node needs to be re-registered" instruction (not in evidence)
- C-023 | answer | fix5: dropped Exact-over-Prefix tie-break (next sentence)
- C-030 | answer | fix5: dropped kubelet-API/exec and "grant granular permissions" claims (adjacent sentences)
- C-031 | answer | fix5: dropped certificates/webhook alternatives (not in evidence)
- D-002 | answer | fix5: dropped VolumeSnapshotContent comparison (not in evidence)
- D-003 | answer | fix5: dropped deletionTimestamp step (separate bullet, not in evidence)
- D-004 | answer | fix5: dropped PVC trigger and pre-provisioning claims (not in quote sentence)
- D-005 | answer | fix5: dropped "active version can be changed later" (not in evidence)
- D-006 | answer | fix5: dropped skew-rule sentence (previous sentence)
- D-007 | answer | fix5: dropped status-field and reschedule/fail-over specifics (next sentence)
- D-012 | answer | fix5: dropped "39 for other EC2 instance types" (not in evidence)
- D-013 | answer | fix5: dropped field name expirationSeconds (previous sentence)
- D-015 | answer | fix5: dropped 256 KiB total-size limit (next sentence)
- D-021 | answer | fix5: dropped force-delete/volume-detach consequences (not in evidence)
- D-023 | answer | fix5: dropped "only one default per CSI driver" (not in evidence)
- D-026 | answer | fix5: dropped Immediate semantics and topology clause (other sentences)
- D-030 | answer | fix5: dropped CrossNamespaceVolumeDataSource alpha gate and dataSourceRef namespace field (not in evidence)

## agent_followups_fixed.jsonl

- F-12 | turn 2 replaced | fix6: old key-count question was partly answered by the 1 MiB ConfigMap cap; new near-miss: corpus says delay = kubelet sync period + cache propagation delay but no page gives the sync period default (grep: sync period/syncFrequency/resync)
- F-05 | turn 2 reworded | fix6: no longer names NoExecute/tolerates; depends on turn 1 for "taints"
- F-09 | turn 2 reworded | fix6: no longer names "readiness probe"; "it" depends on turn 1
- F-11 | turn 2 reworded | fix6: no longer names the PVC; depends on turn 1 for the volume type

## Reviewed, not changed

- C-016 | none | feature-state line is unique on architecture/cgroups.md and the item already carries same-section sentences naming cgroup v1
- C-017, C-018 | none | evidence already names the feature together with its version
- D-015 | no alternative | storage/storage-classes.md says 512 parameters for a StorageClass, a different object, so it is not the same fact
- C-001 | no alternative | architecture/nodes.md states "Lease objects within the kube-node-lease namespace" only across three short lines (none >= 40 chars), so no single-line span qualifies
- 32 untouched quotes (e.g. A-002, C-009, D-031) still span line breaks; left as-is because they were outside the listed fixes
