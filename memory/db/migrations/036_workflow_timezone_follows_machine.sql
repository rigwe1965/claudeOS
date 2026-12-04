-- The four workflows shipped with FacykeOS were seeded with a fixed Africa/Lagos time zone (UTC+1 all year), so on a Germany-based install
-- they ran an hour off in summer and ignored SCHEDULER_TIMEZONE. Remove that pin ONLY from those four rows and ONLY where it still says
-- Africa/Lagos: they then follow this computer's time zone (core/tz.py). A workflow you made or changed yourself is never touched.
-- To undo for one workflow: PATCH it with trigger_spec.timezone set to the zone you want.
UPDATE workflows
   SET trigger_spec = json_remove(trigger_spec, '$.timezone')
 WHERE id IN ('wf-morning-briefing-001', 'wf-memory-curation-001', 'wf-client-report-001', 'wf-qa-sweep-001')
   AND json_valid(trigger_spec)
   AND json_extract(trigger_spec, '$.timezone') = 'Africa/Lagos';
