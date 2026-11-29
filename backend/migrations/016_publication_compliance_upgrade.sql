-- M5 upgrade: видимый/identity-текст, страницы PDF и snapshot правила.
-- Отдельная миграция нужна базам, уже применившим первоначальный 015.
ALTER TABLE publication_manuscript_versions ADD COLUMN visible_text TEXT;
ALTER TABLE publication_manuscript_versions ADD COLUMN identity_text TEXT;
ALTER TABLE publication_manuscript_versions ADD COLUMN page_count INTEGER;
ALTER TABLE publication_compliance_checks ADD COLUMN rule_json TEXT;

UPDATE publication_manuscript_versions
SET visible_text=COALESCE(visible_text,text_content),
    identity_text=COALESCE(identity_text,text_content);
