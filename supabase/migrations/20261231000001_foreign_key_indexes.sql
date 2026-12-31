-- Foreign keys without an index: deleting a fragment, a document, a course or a test
-- question read the whole referencing table, and so did the lists filtered by them.

create index citations_fragment_idx on public.citations (fragment_id);
create index topic_assignments_document_idx on public.topic_assignments (document_id);
create index topic_assignments_course_idx on public.topic_assignments (course_id);
create index teacher_flags_course_idx on public.teacher_flags (course_id);
create index test_answers_question_idx on public.test_answers (question_id);
