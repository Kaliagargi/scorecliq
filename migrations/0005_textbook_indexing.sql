-- Stage 04 · textbook indexing schema
-- Edition-pinned textbook section indexes keeping PDF and printed page numbers distinct.

CREATE TABLE IF NOT EXISTS book_index_revisions (
    index_revision_id TEXT PRIMARY KEY,
    centre_id TEXT NOT NULL,
    document_id TEXT NOT NULL REFERENCES documents(document_id) ON DELETE CASCADE,
    edition TEXT NOT NULL,
    index_hash TEXT NOT NULL,
    page_count INTEGER NOT NULL CHECK (page_count >= 1),
    section_count INTEGER NOT NULL CHECK (section_count >= 0),
    index_json JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (centre_id, document_id, edition, index_hash)
);

CREATE TABLE IF NOT EXISTS book_sections (
    section_pk TEXT PRIMARY KEY,
    index_revision_id TEXT NOT NULL REFERENCES book_index_revisions(index_revision_id) ON DELETE CASCADE,
    centre_id TEXT NOT NULL,
    edition TEXT NOT NULL,
    section_id TEXT NOT NULL,
    title TEXT NOT NULL,
    chapter_number TEXT,
    section_number TEXT,
    pdf_page_start INTEGER NOT NULL CHECK (pdf_page_start >= 1),
    pdf_page_end INTEGER NOT NULL CHECK (pdf_page_end >= pdf_page_start),
    printed_page_start INTEGER,
    printed_page_end INTEGER,
    content_text TEXT NOT NULL,
    page_image_refs_json JSONB NOT NULL DEFAULT '[]'::jsonb
);

CREATE INDEX IF NOT EXISTS idx_book_sections_lookup
    ON book_sections (centre_id, edition, index_revision_id);

INSERT INTO schema_migrations (version, description)
VALUES ('0005_textbook_indexing', 'Textbook indexing: book_index_revisions, book_sections')
ON CONFLICT (version) DO NOTHING;
