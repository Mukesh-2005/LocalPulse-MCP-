-- Remember which version of the website-checker rules produced each result, so that when the rules improve,
-- results made with the older rules are re-checked on the next run.
ALTER TABLE entity_web_status ADD COLUMN checker_version INTEGER NOT NULL DEFAULT 1;
