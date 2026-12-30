ALTER TABLE messages ADD COLUMN body_html TEXT;
UPDATE sources SET state='{}' WHERE plugin='mail';
