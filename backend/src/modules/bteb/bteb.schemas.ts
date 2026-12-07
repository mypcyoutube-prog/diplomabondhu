import { z } from 'zod';

export const idParam = z.object({ id: z.string().regex(/^[0-9a-fA-F]{24}$/, 'Invalid id') });

const urlish = z.string().trim().min(1).max(1000);

/* ---- Sources ---- */
export const sourceBodySchema = z.object({
  name: z.string().trim().min(1).max(200),
  kind: z.enum(['notices', 'results']),
  baseUrl: urlish,
  listUrls: z.array(urlish).max(50).default([]),
  enabled: z.boolean().default(true),
  checkIntervalMinutes: z.number().int().min(15).max(10080).default(180)
});

export const sourceUpdateSchema = sourceBodySchema.partial();

/* ---- Curriculums ---- */
export const curriculumBodySchema = z.object({
  slug: z.string().trim().min(1).max(100).regex(/^[a-z0-9-]+$/, 'Lowercase letters, numbers and dashes only'),
  name: z.string().trim().min(1).max(200),
  examinationType: z.string().trim().max(200).optional(),
  resultCategory: z.string().trim().max(200).optional(),
  semesters: z.array(z.number().int().min(1).max(12)).max(12).default([]),
  enabled: z.boolean().default(true)
});

export const curriculumUpdateSchema = curriculumBodySchema.partial().omit({ slug: true });

/* ---- Notices ---- */
export const noticeStatusBodySchema = z.object({
  status: z.enum(['published', 'rejected'])
});

export const noticeListQuerySchema = z.object({
  page: z.coerce.number().int().min(1).default(1),
  limit: z.coerce.number().int().min(1).max(100).default(20),
  category: z.string().trim().max(50).optional(),
  status: z.enum(['pending', 'published', 'rejected']).optional(),
  q: z.string().trim().max(200).optional()
});

/* ---- Result files ---- */
export const resultListQuerySchema = z.object({
  page: z.coerce.number().int().min(1).default(1),
  limit: z.coerce.number().int().min(1).max(100).default(20),
  curriculumSlug: z.string().trim().max(100).optional(),
  examYear: z.coerce.number().int().optional(),
  status: z.enum(['pending', 'processing', 'processed', 'failed', 'review']).optional()
});

/* ---- Result records (admin browse) ---- */
export const recordListQuerySchema = z.object({
  page: z.coerce.number().int().min(1).default(1),
  limit: z.coerce.number().int().min(1).max(100).default(20),
  curriculumSlug: z.string().trim().max(100).optional(),
  examYear: z.coerce.number().int().optional(),
  semester: z.coerce.number().int().optional(),
  roll: z.string().trim().max(50).optional(),
  registrationNo: z.string().trim().max(50).optional(),
  resultFileId: z.string().regex(/^[0-9a-fA-F]{24}$/).optional()
});

/* ---- Ingest from Python service (service-token protected) ---- */
export const noticeIngestSchema = z.object({
  title: z.string().trim().min(1).max(500),
  category: z.enum([
    'result_notice', 'examination_notice', 'admission_notice', 'registration_notice',
    'form_fillup_notice', 'academic_notice', 'rescrutiny_notice', 'other_official_notice'
  ]),
  sourceUrl: urlish,
  pdfUrl: urlish.optional(),
  pdfSha256: z.string().max(64).optional(),
  publishedAt: z.coerce.date().optional(),
  department: z.string().trim().max(200).optional()
});

export const resultFileIngestSchema = z.object({
  sourceUrl: urlish,
  sha256: z.string().trim().min(32).max(64),
  fileName: z.string().trim().max(300).optional(),
  sizeBytes: z.number().int().min(0).optional(),
  curriculumSlug: z.string().trim().max(100).optional(),
  examYear: z.number().int().min(2000).max(2100).optional(),
  semester: z.number().int().min(1).max(12).optional(),
  examSession: z.string().trim().max(100).optional(),
  resultType: z.enum(['regular', 'rescrutiny', 'revised', 'other']).default('regular')
});

// The Python importer reports the outcome of parsing each result PDF so the
// admin panel shows the real pipeline state instead of a forever-'pending' list.
export const resultFileStatusSchema = z.object({
  status: z.enum(['processing', 'processed', 'failed', 'review']),
  recordCount: z.number().int().min(0).max(10_000_000).optional(),
  error: z.string().trim().max(2000).optional()
});

export const resultRecordIngestSchema = z.object({
  resultFileId: z.string().regex(/^[0-9a-fA-F]{24}$/),
  roll: z.string().trim().min(1).max(50),
  registrationNo: z.string().trim().max(50).optional(),
  name: z.string().trim().max(300).optional(),
  fatherName: z.string().trim().max(300).optional(),
  motherName: z.string().trim().max(300).optional(),
  institute: z.string().trim().max(300).optional(),
  technology: z.string().trim().max(300).optional(),
  cgpa: z.number().min(0).max(4).optional(),
  gpa: z.number().min(0).max(4).optional(),
  // Cumulative gpa-map sheets: values are GPAs or the board's own 'ref'/'fail'
  // tokens — never coerced, so the marksheet shows every semester honestly.
  semesterGpas: z
    .record(
      z.string().regex(/^gpa[0-9]{1,2}$/),
      z.union([z.number().min(0).max(4), z.literal('ref'), z.literal('fail'), z.null()])
    )
    .optional(),
  examSemester: z.number().int().min(1).max(12).optional(),
  status: z.enum(['pass', 'fail', 'referred', 'unknown']).optional(),
  // Exam metadata stamped from the official results-page title so records
  // support year filtering and year-based pruning.
  curriculumSlug: z.string().trim().max(100).optional(),
  examYear: z.number().int().min(2000).max(2100).optional(),
  semester: z.number().int().min(1).max(12).optional(),
  subjects: z.array(z.object({
    code: z.string().trim().max(50).optional(),
    name: z.string().trim().max(300).optional(),
    grade: z.string().trim().max(20).optional(),
    gpa: z.number().min(0).max(4).optional()
  })).max(100).default([])
});

export const bulkRecordsIngestSchema = z.object({
  records: z.array(resultRecordIngestSchema).min(1).max(5000)
});

/* ---- Sync job ingest from Python monitor ---- */
export const syncJobIngestSchema = z.object({
  kind: z.enum(['notices', 'results']),
  status: z.enum(['success', 'failed']),
  startedAt: z.coerce.date(),
  finishedAt: z.coerce.date().optional(),
  sourceId: z.string().regex(/^[0-9a-fA-F]{24}$/).optional(),
  itemsFound: z.number().int().min(0).optional(),
  itemsNew: z.number().int().min(0).optional(),
  itemsDuplicate: z.number().int().min(0).optional(),
  error: z.string().trim().max(2000).optional(),
  triggeredBy: z.enum(['cron', 'admin', 'manual']).default('cron'),
  logs: z.array(z.string().max(500)).max(200).optional()
});

/* ---- Import job progress / processing errors from the Python importer (service-token) ---- */
export const importJobProgressSchema = z.object({
  status: z.enum(['queued', 'running', 'paused', 'completed', 'failed']).optional(),
  totalItems: z.number().int().min(0).optional(),
  processedItems: z.number().int().min(0).optional(),
  newItems: z.number().int().min(0).optional(),
  duplicateItems: z.number().int().min(0).optional(),
  failedItems: z.number().int().min(0).optional(),
  cursor: z.string().trim().max(1000).nullish(),
  // The live Python importer sends error/finishedAt as null when a run starts
  // (to clear stale values) — null must be accepted, not rejected with 400.
  error: z.string().trim().max(2000).nullish(),
  startedAt: z.coerce.date().nullish(),
  finishedAt: z.coerce.date().nullish()
});

export const processingErrorIngestSchema = z.object({
  stage: z.enum(['download', 'parse', 'validation', 'ocr', 'import', 'other']),
  message: z.string().trim().min(1).max(2000),
  resultFileId: z.string().regex(/^[0-9a-fA-F]{24}$/).optional(),
  noticeId: z.string().regex(/^[0-9a-fA-F]{24}$/).optional(),
  importJobId: z.string().regex(/^[0-9a-fA-F]{24}$/).optional(),
  payloadSnippet: z.string().max(4000).optional()
});

/* ---- Historical import jobs ---- */
export const importJobBodySchema = z.object({
  kind: z.enum(['notices', 'results']),
  filters: z.object({
    curriculumSlug: z.string().trim().max(100).optional(),
    examYear: z.number().int().min(2000).max(2100).optional(),
    semester: z.number().int().min(1).max(12).optional(),
    sourceId: z.string().regex(/^[0-9a-fA-F]{24}$/).optional(),
    // Re-parse already-imported result PDFs with the improved parser.
    // Records upsert on {resultFileId, roll} — idempotent, never duplicates.
    reparse: z.boolean().optional(),
    // Probe EVERY notice PDF for gazette content (any category), not just
    // result_notice items — real gazettes often attach to other notices.
    deepScan: z.boolean().optional(),
    // Walk the official results page: 2019–2026 diploma gazettes published as
    // Drive folders + direct PDFs on bteb.gov.bd's "ফলাফল" page.
    resultsPage: z.boolean().optional(),
    // Quota guard: only import gazettes from this exam year onwards.
    minYear: z.number().int().min(2000).max(2100).optional()
  }).default({})
});

export const importJobStatusSchema = z.object({
  status: z.enum(['running', 'paused', 'failed'])
});

/* ---- Student-facing official result search (Phase D) ---- */
export const btebSearchQuerySchema = z.object({
  roll: z.string().trim().min(1).max(20),
  registrationNo: z.string().trim().max(50).optional(),
  page: z.coerce.number().int().min(1).default(1),
  limit: z.coerce.number().int().min(1).max(50).default(20)
});
