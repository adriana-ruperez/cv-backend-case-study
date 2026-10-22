BEGIN;

DO $$
BEGIN
    IF EXISTS (
        SELECT 1
        FROM career_details cd
        JOIN cv_items i ON i.id = cd.cv_item_id
        JOIN cv_sections s ON s.id = i.section_id
        WHERE s.type <> 'employment'
    ) THEN
        RAISE EXCEPTION 'career_details contains a non-employment item';
    END IF;
END $$;

CREATE TABLE people (
    id UUID PRIMARY KEY,
    user_id VARCHAR NOT NULL,
    CONSTRAINT uq_people_id_user_id UNIQUE (id, user_id)
);
CREATE INDEX ix_people_user_id ON people (user_id);

ALTER TABLE cvs ADD COLUMN person_id UUID;
INSERT INTO people (id, user_id) SELECT id, user_id FROM cvs;
UPDATE cvs SET person_id = id;
ALTER TABLE cvs ALTER COLUMN person_id SET NOT NULL;
ALTER TABLE cvs ADD CONSTRAINT fk_cvs_person_account
    FOREIGN KEY (person_id, user_id) REFERENCES people (id, user_id);
CREATE INDEX ix_cvs_person_id ON cvs (person_id);

CREATE TABLE shared_employments (
    id UUID PRIMARY KEY,
    person_id UUID NOT NULL REFERENCES people (id)
);
CREATE INDEX ix_shared_employments_person_id ON shared_employments (person_id);

ALTER TABLE cv_items ADD COLUMN shared_employment_id UUID;
INSERT INTO shared_employments (id, person_id)
SELECT i.id, c.person_id
FROM cv_items i
JOIN cv_sections s ON s.id = i.section_id
JOIN cvs c ON c.id = s.cv_id
WHERE s.type = 'employment';
UPDATE cv_items i
SET shared_employment_id = i.id
FROM cv_sections s
WHERE s.id = i.section_id AND s.type = 'employment';
ALTER TABLE cv_items ADD CONSTRAINT cv_items_shared_employment_id_fkey
    FOREIGN KEY (shared_employment_id) REFERENCES shared_employments (id);
CREATE INDEX ix_cv_items_shared_employment_id ON cv_items (shared_employment_id);

ALTER TABLE career_details DROP CONSTRAINT career_details_cv_item_id_fkey;
ALTER TABLE career_details RENAME COLUMN cv_item_id TO shared_employment_id;
ALTER TABLE career_details ADD CONSTRAINT career_details_shared_employment_id_fkey
    FOREIGN KEY (shared_employment_id) REFERENCES shared_employments (id) ON DELETE CASCADE;

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM cvs WHERE person_id IS NULL)
       OR EXISTS (
           SELECT 1 FROM cv_items i
           JOIN cv_sections s ON s.id = i.section_id
           WHERE s.type = 'employment' AND i.shared_employment_id IS NULL
       )
       OR (SELECT count(*) FROM shared_employments) <> (
           SELECT count(*) FROM cv_items i
           JOIN cv_sections s ON s.id = i.section_id
           WHERE s.type = 'employment'
       )
       OR EXISTS (
           SELECT 1 FROM career_details cd
           WHERE cd.shared_employment_id NOT IN (SELECT id FROM shared_employments)
       ) THEN
        RAISE EXCEPTION 'shared career backfill verification failed';
    END IF;
END $$;

COMMIT;
