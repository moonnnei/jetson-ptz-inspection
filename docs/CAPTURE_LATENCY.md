# Capture workflow latency

First-time commissioning and regular revisits use different paths. A restart, display-name change or browsing history does not by itself require a new scan. Changed scenes or failed identity checks still require investigation and, where necessary, fresh references.

## Execution profiles

The optional operator file `var/inspection-console/capture-speed.json`, relative to the configured console root, selects the execution policy:

```json
{"schema_version": 1, "profile": "balanced_v1"}
```

The default is `balanced_v1`. `legacy_v1` retains per-target commissioning returns, wide-angle regular transits and the earlier route policy for controlled comparisons or rollback. Change this developer switch only while all tasks are idle. It is sampled once per finite task and cannot alter a running task's prepared limits.

Both profiles retain bounded motion, position observations, cancellation, STOP confirmation, identity checks, full image dimensions and image-quality acceptance. Both require two accepted fresh observations for regular capture. Balanced mode permits one additional bounded quality retry; rejected frames never count as accepted observations.

## Balanced commissioning

At most 12 queued targets from one scene share a finite batch, one image worker and one detector session. Each target still maintains a fresh appearance chain, selects bounded optical zoom, physically leaves the target and independently revisits the saved position. Two fresh revisit checks precede commissioning.

After a target is verified, the next target starts from the actual current position. The batch returns to its original anchor once at the end. Target records identify the deferred return; a separate batch record confirms the actual final return. Cancellation or unconfirmed STOP prevents the next target and return. Partial batches remain partial.

This is sequential target verification with a shared final return, not a two-pass commissioning implementation.

## Regular revisits

Balanced mode holds magnification during intermediate transfers and applies the target magnification at the endpoint. Long transfers retain bounded absolute steps. Intermediate transit points require observed arrival but omit photographic settling; capture endpoints retain full arrival and settling checks.

Deterministic nearest-neighbor initialization and bounded 2-opt improvement include the return to the anchor. Estimated cost includes angle, zoom change, step count and settling. These constants are engineering estimates, not a camera-calibrated travel-time model. Physical axes never wrap across their endpoints. The saved scheduler route is updated to the actual adapter order before motion, with an identical target set.

## State polling

`GET /api/updates?revision=<revision>` returns `unchanged: true` with current runtime statuses when the stored registry revision is unchanged. STOP errors and worker changes remain visible even without registry writes. A changed revision returns `unchanged: false`, causing the client to load `/api/state`.

The browser permits one state load at a time and suspends state polling while hidden. Mutations and explicit refreshes request full state. Existing full-state and export endpoints remain available. Repeated candidates, scenes and historical jobs do not need transmission on every idle poll.

## Measurement

The balanced profile also permits one fresh-photograph retry per target after a registration or appearance rejection. It waits using the existing 1.2-second quality settling hook, discards any preceding accepted observation, and still requires two new successful observations within the existing four-attempt cap. Ambiguous identity, invalid geometry, transport errors and unconfirmed STOP do not use this retry. This improves tolerance of transient acquisition conditions, not the acceptance thresholds, and does not guarantee recovery from changed lighting or references.

Records separate move/settle, capture/normalization, identity matching, quality and evidence. Motion counters further separate command, guard, observed arrival, settling and STOP. Worker counters expose process reuse. Host receipt timestamps do not prove exposure timestamps.

Compare the same physical targets, references, image dimensions, acceptance thresholds, return pose and background workload. Report complete-round time and acceptance together: fast rejection is not successful acceleration. Hot service restart is not cold device boot.

One paired six-meter hardware observation completed legacy capture in 108.45 seconds and balanced capture in 61.36 seconds, both 6/6 with confirmed return and STOP. Legacy needed one quality retry; balanced needed none. This is an engineering observation, not a general performance guarantee. First commissioning and different lighting need separate measurements.

These changes introduce no reading model, super-resolution stage, reduced-resolution formal images or weaker acceptance threshold. Mechanical travel, focus, useful source pixels and identity computation remain real limits.

First commissioning on the same six physical targets completed a later balanced batch in 452.46 seconds, compared with a legacy queue of 482.56 seconds. The reference scans, proposal boxes and scene background differed, so this is an end-to-end observation rather than an isolated algorithm comparison. The gain is modest, about 6%; fresh appearance-chain checks remain expensive. All six presets then passed a new regular revisit in 66.53 seconds, including one rejected blurry frame followed by a successful retry.

Two unsuccessful intermediate trials are retained separately: a 4/6 batch affected by progress/materialization revision conflicts, and a five-item queue with one frame-boundary rejection plus a target omitted by a merged review representative. The service now holds the shared Store lock only for queue snapshot/materialization, gives live keepers priority over merged observations, distinguishes partial batches, and waits for the final batch return before declaring initialization complete. These changes do not relax image or identity rejection.
