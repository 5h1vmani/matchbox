-- Matchbox migration 011: shortlist flag for hand-picked roles.
--
-- One boolean column on `job`. Set via POST /api/discovery/shortlist;
-- drives the "Shortlist" filter chip in Browse so the user can surface
-- their 10-20 picks from 700+ roles without any other filter.
-- DEFAULT 0 means existing rows are simply "not shortlisted" after migration.
ALTER TABLE job ADD COLUMN shortlisted INTEGER NOT NULL DEFAULT 0 CHECK (shortlisted IN (0,1));
