ALTER TABLE assessment_analysis ADD COLUMN transcriber_id TEXT;
ALTER TABLE assessment_analysis ADD COLUMN transcription_review INTEGER NOT NULL DEFAULT 0 CHECK (transcription_review IN (0, 1));
UPDATE assessment_analysis SET transcriber_id = 'aws-transcribe' WHERE provider_bucket IS NOT NULL;
UPDATE assessment_analysis SET transcription_review = 1 WHERE transcriber_id = 'aws-transcribe' AND transcript IS NOT NULL AND (confidence IS NULL OR confidence < 0.8);
