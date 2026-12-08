import type { FilterQuery, Model } from 'mongoose';
import { Types } from 'mongoose';
import { conflict, notFound } from '../../core/errors';
import { BtebSource, type IBtebSource } from '../../models/bteb-source.model';
import { BtebCurriculum, type IBtebCurriculum } from '../../models/bteb-curriculum.model';
import { BtebNotice, type IBtebNotice } from '../../models/bteb-notice.model';
import { BtebResultFile, type IBtebResultFile } from '../../models/bteb-result-file.model';
import { BtebResultRecord, type IBtebResultRecord } from '../../models/bteb-result-record.model';
import { BtebSyncJob, type IBtebSyncJob } from '../../models/bteb-sync-job.model';
import { BtebImportJob, type IBtebImportJob } from '../../models/bteb-import-job.model';
import { BtebProcessingError, type IBtebProcessingError } from '../../models/bteb-processing-error.model';

export interface ListMeta { page: number; limit: number; total: number }

// Note: MongoDB matches `deletedAt: null` against both null AND missing fields,
// so this helper is safe for models without a soft-delete field too.
async function paginate<T>(
  model: Model<T>,
  filter: FilterQuery<T>,
  page: number,
  limit: number,
  sort: Record<string, 1 | -1> = { createdAt: -1 }
): Promise<{ items: unknown[]; meta: ListMeta }> {
  const withSoftDelete = { ...filter, deletedAt: null } as FilterQuery<T>;
  const total = await model.countDocuments(withSoftDelete);
  const items = await model.find(withSoftDelete)
    .sort(sort)
    .skip((page - 1) * limit)
    .limit(limit)
    .lean();
  return { items: items as unknown[], meta: { page, limit, total } };
}

/* ---- Sources ---- */
export async function createSource(body: Partial<IBtebSource>, userId: string): Promise<IBtebSource> {
  const dup = await BtebSource.findOne({ kind: body.kind, name: body.name, deletedAt: null }).lean();
  if (dup) throw conflict('A source with this name already exists');
  return BtebSource.create({ ...body, createdBy: new Types.ObjectId(userId) } as unknown as Partial<IBtebSource>);
}

export async function listSources(page: number, limit: number) {
  return paginate(BtebSource, {}, page, limit);
}

export async function updateSource(id: string, body: Partial<IBtebSource>): Promise<IBtebSource> {
  const doc = await BtebSource.findOne({ _id: id, deletedAt: null });
  if (!doc) throw notFound('Source not found');
  Object.assign(doc, body);
  return doc.save();
}

export async function deleteSource(id: string): Promise<void> {
  const doc = await BtebSource.findOneAndUpdate({ _id: id, deletedAt: null }, { deletedAt: new Date() });
  if (!doc) throw notFound('Source not found');
}

/* ---- Curriculums ---- */
export async function createCurriculum(body: Partial<IBtebCurriculum>, userId: string): Promise<IBtebCurriculum> {
  const dup = await BtebCurriculum.findOne({ slug: body.slug, deletedAt: null }).lean();
  if (dup) throw conflict('A curriculum with this slug already exists');
  return BtebCurriculum.create({ ...body, createdBy: new Types.ObjectId(userId) } as unknown as Partial<IBtebCurriculum>);
}

export async function listCurriculums(page: number, limit: number) {
  return paginate(BtebCurriculum, {}, page, limit, { slug: 1 });
}

export async function updateCurriculum(id: string, body: Partial<IBtebCurriculum>): Promise<IBtebCurriculum> {
  const doc = await BtebCurriculum.findOne({ _id: id, deletedAt: null });
  if (!doc) throw notFound('Curriculum not found');
  Object.assign(doc, body);
  return doc.save();
}

export async function deleteCurriculum(id: string): Promise<void> {
  const doc = await BtebCurriculum.findOneAndUpdate({ _id: id, deletedAt: null }, { deletedAt: new Date() });
  if (!doc) throw notFound('Curriculum not found');
}

/* ---- Notices ---- */
export interface NoticeListOptions { page: number; limit: number; category?: string; status?: string; q?: string }

export async function listNotices(opts: NoticeListOptions) {
  const filter: FilterQuery<IBtebNotice> = {};
  if (opts.category) filter.category = opts.category;
  if (opts.status) filter.status = opts.status;
  if (opts.q) filter.title = { $regex: opts.q.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), $options: 'i' };
  return paginate(BtebNotice, filter, opts.page, opts.limit);
}

/**
 * Idempotent notice ingest by sourceUrl. Returns 'created' or 'duplicate' so
 * the automation can count new vs. seen items without ever duplicating.
 */
export async function updateNoticeStatus(id: string, status: 'published' | 'rejected'): Promise<IBtebNotice> {
  const notice = await BtebNotice.findOneAndUpdate(
    { _id: id, deletedAt: null },
    { $set: { status } },
    { new: true }
  ).lean();
  if (!notice) throw notFound('Notice not found');
  return notice as unknown as IBtebNotice;
}

export async function ingestNotice(body: Record<string, unknown>): Promise<{ action: 'created' | 'duplicate'; notice: IBtebNotice }> {
  const existing = await BtebNotice.findOne({ sourceUrl: body.sourceUrl }).lean();
  if (existing) return { action: 'duplicate', notice: existing as unknown as IBtebNotice };
  const notice = await BtebNotice.create(body as Partial<IBtebNotice>);
  return { action: 'created', notice };
}

/* ---- Result files ---- */
export interface ResultFileListOptions { page: number; limit: number; curriculumSlug?: string; examYear?: number; status?: string }

export async function listResultFiles(opts: ResultFileListOptions) {
  const filter: FilterQuery<IBtebResultFile> = {};
  if (opts.curriculumSlug) filter.curriculumSlug = opts.curriculumSlug;
  if (opts.examYear) filter.examYear = opts.examYear;
  if (opts.status) filter.status = opts.status;
  return paginate(BtebResultFile, filter, opts.page, opts.limit, { createdAt: -1 });
}

/** Idempotent result-file registration by sha256/sourceUrl. */
export async function ingestResultFile(body: Record<string, unknown>): Promise<{ action: 'created' | 'duplicate'; file: IBtebResultFile }> {
  const existing = await BtebResultFile.findOne({ $or: [{ sha256: body.sha256 }, { sourceUrl: body.sourceUrl }] }).lean();
  if (existing) return { action: 'duplicate', file: existing as unknown as IBtebResultFile };
  const file = await BtebResultFile.create(body as Partial<IBtebResultFile>);
  return { action: 'created', file };
}

/** Parse-outcome status reported by the Python importer. Failures keep the
 * offending message in `warnings` so the admin panel can show WHY a file
 * failed (e.g. scanned PDF with no OCR) instead of a bare status flip. */
export async function updateResultFileStatus(
  id: string,
  body: { status: 'processing' | 'processed' | 'failed' | 'review'; recordCount?: number; error?: string }
): Promise<IBtebResultFile> {
  if (!Types.ObjectId.isValid(id)) throw notFound('Result file not found');
  const update: Record<string, unknown> = { $set: { status: body.status } };
  if (body.recordCount !== undefined) (update.$set as Record<string, unknown>).recordCount = body.recordCount;
  if (body.error) update.$addToSet = { warnings: body.error };
  const file = await BtebResultFile.findOneAndUpdate({ _id: id, deletedAt: null }, update, { new: true }).lean();
  if (!file) throw notFound('Result file not found');
  return file as unknown as IBtebResultFile;
}

/* ---- Result records ---- */
export interface RecordListOptions {
  page: number; limit: number; curriculumSlug?: string; examYear?: number; semester?: number;
  roll?: string; registrationNo?: string; resultFileId?: string;
}

export async function listRecords(opts: RecordListOptions) {
  const filter: FilterQuery<IBtebResultRecord> = {};
  if (opts.curriculumSlug) filter.curriculumSlug = opts.curriculumSlug;
  if (opts.examYear) filter.examYear = opts.examYear;
  if (opts.semester) filter.semester = opts.semester;
  if (opts.roll) filter.roll = opts.roll;
  if (opts.registrationNo) filter.registrationNo = opts.registrationNo;
  if (opts.resultFileId) filter.resultFileId = opts.resultFileId;
  return paginate(BtebResultRecord, filter, opts.page, opts.limit, { examYear: -1, semester: -1 });
}

export interface RecordIngestRow {
  resultFileId: string; roll: string; registrationNo?: string; name?: string; fatherName?: string;
  motherName?: string; institute?: string; technology?: string; cgpa?: number; gpa?: number;
  status?: string; subjects?: unknown[];
  // Cumulative gpa-map sheets: every semester's GPA on one line.
  semesterGpas?: Record<string, number | string | null>;
  examSemester?: number;
  // Exam metadata from the official results-page title.
  curriculumSlug?: string; examYear?: number; semester?: number;
}

/**
 * Bulk upsert of extracted rows.
 *
 * - A revised result always arrives as a NEW file with its own rows, so
 *   student history is never lost and duplicates are counted, not created.
 * - A duplicate (resultFileId, roll) row IS refreshed via $set: a re-parse of
 *   the same gazette (parser upgrade / --reparse backfill) must replace the
 *   extracted values — including fixing rows an older parser garbled — with
 *   what the current parser reads from the same official PDF.
 */
export async function ingestRecords(rows: RecordIngestRow[]): Promise<{ inserted: number; duplicates: number; invalidFileRefs: number }> {
  const fileIds = [...new Set(rows.map((r) => r.resultFileId))];
  const validFiles = await BtebResultFile.countDocuments({ _id: { $in: fileIds }, deletedAt: null });
  if (validFiles !== fileIds.length) return { inserted: 0, duplicates: 0, invalidFileRefs: fileIds.length - validFiles };

  let inserted = 0;
  let duplicates = 0;
  const batchSize = 500;
  for (let i = 0; i < rows.length; i += batchSize) {
    const batch = rows.slice(i, i + batchSize);
    const bulk = batch.map((r) => {
      // Drop undefined values so $set never writes explicit nulls for fields
      // the source PDF simply does not contain.
      const doc: Record<string, unknown> = {};
      for (const [k, v] of Object.entries(r)) {
        if (v !== undefined) doc[k] = v;
      }
      doc.subjects = r.subjects ?? [];
      return {
        updateOne: {
          filter: { resultFileId: new Types.ObjectId(r.resultFileId), roll: r.roll },
          // $set applies on insert AND on duplicate-match — new rows are
          // created, existing rows are refreshed in place.
          update: { $set: doc },
          upsert: true
        }
      };
    });
    const res = await BtebResultRecord.bulkWrite(bulk, { ordered: false });
    inserted += res.upsertedCount;
    duplicates += batch.length - res.upsertedCount;
  }
  return { inserted, duplicates, invalidFileRefs: 0 };
}

/* ---- Sync jobs ---- */
export async function listSyncJobs(page: number, limit: number) {
  return paginate(BtebSyncJob, {}, page, limit);
}

export async function createSyncJob(body: Partial<IBtebSyncJob>): Promise<IBtebSyncJob> {
  return BtebSyncJob.create(body as unknown as Partial<IBtebSyncJob>);
}

/* ---- Import jobs ---- */
export async function listImportJobs(page: number, limit: number) {
  return paginate(BtebImportJob, {}, page, limit);
}

export async function createImportJob(body: Partial<IBtebImportJob>, userId: string): Promise<IBtebImportJob> {
  return BtebImportJob.create({ ...body, triggeredBy: 'admin', createdBy: new Types.ObjectId(userId), status: 'queued' } as unknown as Partial<IBtebImportJob>);
}

export async function updateImportJobStatus(id: string, status: 'running' | 'paused' | 'failed'): Promise<IBtebImportJob> {
  const doc = await BtebImportJob.findById(id);
  if (!doc) throw notFound('Import job not found');
  if (doc.status === 'completed') throw conflict('Job already completed');
  doc.status = status;
  if (status === 'running' && !doc.startedAt) doc.startedAt = new Date();
  return doc.save();
}

/**
 * Progress + lifecycle updates from the Python importer (service-token
 * protected). The importer owns the running/paused/completed/failed
 * transitions for the job it executes; completed jobs are frozen so a stale
 * worker cannot rewrite history.
 */
export async function updateImportJobProgress(
  id: string,
  body: {
    status?: 'queued' | 'running' | 'paused' | 'completed' | 'failed';
    totalItems?: number;
    processedItems?: number;
    newItems?: number;
    duplicateItems?: number;
    failedItems?: number;
    cursor?: string | null;
    error?: string | null;
    startedAt?: Date | null;
    finishedAt?: Date | null;
  }
): Promise<IBtebImportJob> {
  const doc = await BtebImportJob.findById(id);
  if (!doc) throw notFound('Import job not found');
  if (doc.status === 'completed') {
    throw conflict('Job already completed');
  }
  if (body.status !== undefined) doc.status = body.status;
  if (body.totalItems !== undefined) doc.totalItems = body.totalItems;
  if (body.processedItems !== undefined) doc.processedItems = body.processedItems;
  if (body.newItems !== undefined) doc.newItems = body.newItems;
  if (body.duplicateItems !== undefined) doc.duplicateItems = body.duplicateItems;
  if (body.failedItems !== undefined) doc.failedItems = body.failedItems;
  if (body.cursor !== undefined) doc.cursor = body.cursor;
  if (body.error !== undefined) doc.error = body.error;
  if (body.startedAt !== undefined) doc.startedAt = body.startedAt;
  if (body.finishedAt !== undefined) doc.finishedAt = body.finishedAt;
  if (body.status === 'running' && !doc.startedAt) doc.startedAt = new Date();
  return doc.save();
}

export async function createProcessingError(body: {
  stage: 'download' | 'parse' | 'validation' | 'ocr' | 'import' | 'other';
  message: string;
  resultFileId?: string;
  noticeId?: string;
  importJobId?: string;
  payloadSnippet?: string;
}): Promise<IBtebProcessingError> {
  return BtebProcessingError.create({
    stage: body.stage,
    message: body.message,
    ...(body.resultFileId ? { resultFileId: new Types.ObjectId(body.resultFileId) } : {}),
    ...(body.noticeId ? { noticeId: new Types.ObjectId(body.noticeId) } : {}),
    ...(body.importJobId ? { importJobId: new Types.ObjectId(body.importJobId) } : {}),
    ...(body.payloadSnippet ? { payloadSnippet: body.payloadSnippet } : {})
  });
}

/* ---- Processing errors ---- */
export async function listProcessingErrors(page: number, limit: number, resolved?: boolean) {
  const filter: FilterQuery<IBtebProcessingError> = {};
  if (resolved !== undefined) filter.resolved = resolved;
  return paginate(BtebProcessingError, filter, page, limit);
}

/* ---- Student-facing official result search (Phase D) ---- */

export interface BtebSearchOptions {
  roll: string;
  registrationNo?: string;
  page: number;
  limit: number;
}

export interface BtebExamInfo {
  sourceUrl: string;
  resultType: string;
  curriculumSlug?: string;
  examYear?: number;
  semester?: number;
  examSession?: string;
}

/**
 * Search the extracted official BTEB result records by roll (and optionally
 * registration number). Each hit carries the real exam metadata of the
 * gazette it came from — nothing is invented; fields absent from the source
 * PDF stay absent in the response.
 */
export async function searchRecords(opts: BtebSearchOptions) {
  const filter: FilterQuery<IBtebResultRecord> = { roll: opts.roll };
  if (opts.registrationNo) filter.registrationNo = opts.registrationNo;
  // Exam-aware order: a later correction gazette (higher examYear, then the
  // newer file) always ranks above the older sheet it corrected.
  const { items, meta } = await paginate(BtebResultRecord, filter, opts.page, opts.limit, { examYear: -1, semester: -1, createdAt: -1 });
  const fileIds = [...new Set((items as IBtebResultRecord[]).map((r) => String(r.resultFileId)))];
  const files = await BtebResultFile.find({ _id: { $in: fileIds }, deletedAt: null }).lean();
  const fileMap = new Map(files.map((f) => [String(f._id), f]));
  const enriched = (items as IBtebResultRecord[]).map((r) => {
    const f = fileMap.get(String(r.resultFileId));
    const exam: BtebExamInfo | null = f
      ? {
          sourceUrl: f.sourceUrl,
          resultType: f.resultType,
          curriculumSlug: f.curriculumSlug,
          examYear: f.examYear,
          semester: f.semester,
          examSession: f.examSession,
        }
      : null;
    return { ...r, exam };
  });
  return { items: enriched, meta };
}

/**
 * Real search-form metadata: configured curriculums (DB) and the exam years
 * that actually exist in the imported official gazettes (DB) — no hardcoded
 * values, no fake options.
 */
/* ---- Official marksheet view (latest-per-semester + refer history) ---- */

export interface BtebMarksheetSubject {
  code?: string;
  name?: string;
  grade?: string;
  gpa?: number;
}

export interface BtebMarksheetHistoryRow {
  examYear?: number | null;
  semester?: number | null;
  status?: string | null;
  gpa?: number | null;
  subjects: BtebMarksheetSubject[];
  publishedAt?: string | null;
  sourceUrl?: string | null;
}

export interface BtebMarksheetSemester {
  key: string;
  curriculumSlug?: string | null;
  semester?: number | null;
  examYear?: number | null;
  status?: string | null;
  gpa?: number | null;
  cgpa?: number | null;
  institute?: string | null;
  technology?: string | null;
  subjects: BtebMarksheetSubject[];
  pendingSubjects: string[];
  clearedSubjects: string[];
  publishedAt?: string | null;
  sourceUrl?: string | null;
  history: BtebMarksheetHistoryRow[];
  /** 'cumulative' = surfaced from the institute-wise gpa-map result book. */
  source?: 'gazette' | 'cumulative';
}

export interface BtebMarksheet {
  roll: string;
  name?: string | null;
  curriculumSlug?: string | null;
  institute?: string | null;
  semesters: BtebMarksheetSemester[];
  yetToPassCodes: string[];
  yetToPassCount: number;
}

/**
 * Academic journey for a roll built ONLY from extracted official records.
 *
 * - Records are grouped per (curriculum, semester); the newest gazette wins
 *   for the headline row (a board-challenge correction supersedes the sheet
 *   it corrected), while every older appearance is kept in `history`.
 * - `pendingSubjects` lists subject codes still referred in the newest sheet
 *   for that semester — the honest "yet to pass" badge source.
 * - `clearedSubjects` lists codes that were referred in an older sheet of the
 *   SAME semester and no longer appear in the newest one (ref → pass).
 * - Institute-wise CUMULATIVE result books print every semester's GPA on one
 *   line per student (`712990 { gpa7: 3.54, gpa6: 3.45, gpa5: ref, ... }`).
 *   Those gpa-maps are surfaced so the marksheet shows the WHOLE program, not
 *   just semesters that got dedicated gazettes. A newer cumulative book
 *   supersedes an older dedicated sheet of the same semester (latest official
 *   book wins); earlier semesters keep `examYear: null` because the board
 *   prints no per-semester year on the cumulative line — nothing is invented.
 */
export async function buildMarksheet(roll: string): Promise<BtebMarksheet> {
  const docs = (await BtebResultRecord
    .find({ roll, deletedAt: null })
    .sort({ examYear: 1, createdAt: 1, _id: 1 })
    .limit(300)
    .lean()) as unknown as IBtebResultRecord[];

  const fileIds = [...new Set(docs.map((d) => String(d.resultFileId)))];
  const files = await BtebResultFile.find({ _id: { $in: fileIds }, deletedAt: null }).lean();
  const fileMap = new Map(files.map((f) => [String(f._id), f]));

  interface Row {
    doc: IBtebResultRecord;
    curriculum: string | null;
    semester: number | null;
    examYear: number | null;
    publishedAt: Date | null;
    // Full ObjectId hex string: embeds a 4-byte timestamp AND a per-process
    // incrementing counter, so files imported within the SAME second still
    // sort in true creation order (first-8-chars alone would tie).
    fileOrder: string;
  }
  const groups = new Map<string, Row[]>();
  const newestDedicatedOrder = new Map<string, string>();
  for (const doc of docs) {
    const f = fileMap.get(String(doc.resultFileId));
    const row: Row = {
      doc,
      curriculum: doc.curriculumSlug ?? f?.curriculumSlug ?? null,
      semester: doc.semester ?? f?.semester ?? null,
      examYear: doc.examYear ?? f?.examYear ?? null,
      publishedAt: ((f as { createdAt?: Date } | undefined)?.createdAt) ?? doc.createdAt ?? null,
      // ObjectId's first 4 bytes are a creation timestamp — a stable proxy for
      // which gazette file was imported later.
      fileOrder: String(doc.resultFileId),
    };
    const key = `${row.curriculum ?? ''}|${row.semester ?? ''}`;
    const list = groups.get(key) ?? [];
    list.push(row);
    groups.set(key, list);
  }

  const semesters: BtebMarksheetSemester[] = [];
  const pendingAll = new Set<string>();
  for (const [key, rows] of groups) {
    // Newest = highest examYear, then the newest file (ObjectId embeds a timestamp).
    rows.sort((a, b) => {
      const ya = a.examYear ?? 0;
      const yb = b.examYear ?? 0;
      if (ya !== yb) return ya - yb;
      return a.fileOrder < b.fileOrder ? -1 : a.fileOrder > b.fileOrder ? 1 : 0;
    });
    const latest = rows[rows.length - 1];
    newestDedicatedOrder.set(key, latest.fileOrder);
    const pendingSubjects: string[] = [];
    if (latest.doc.status === 'referred' || latest.doc.status === 'fail') {
      for (const s of latest.doc.subjects ?? []) {
        if (s.code && !pendingSubjects.includes(String(s.code))) pendingSubjects.push(String(s.code));
      }
    }

    // ref -> pass: a subject referred in an older sheet of the SAME semester
    // that is no longer pending in the newest sheet (a pass sheet has no
    // pending subjects, so every previously-referred code counts as cleared).
    const latestPending = new Set(pendingSubjects);
    const clearedSubjects: string[] = [];
    for (const prev of rows.slice(0, -1)) {
      if (prev.doc.status !== 'referred' && prev.doc.status !== 'fail') continue;
      for (const s of prev.doc.subjects ?? []) {
        const code = String(s.code ?? '');
        if (code && !latestPending.has(code) && !clearedSubjects.includes(code)) clearedSubjects.push(code);
      }
    }

    semesters.push({
      key,
      curriculumSlug: latest.curriculum,
      semester: latest.semester,
      examYear: latest.examYear,
      status: latest.doc.status ?? null,
      gpa: latest.doc.gpa ?? null,
      cgpa: latest.doc.cgpa ?? null,
      institute: latest.doc.institute ?? null,
      technology: latest.doc.technology ?? null,
      subjects: latest.doc.subjects ?? [],
      pendingSubjects,
      clearedSubjects,
      publishedAt: latest.publishedAt ? latest.publishedAt.toISOString() : null,
      sourceUrl: (fileMap.get(String(latest.doc.resultFileId))?.sourceUrl as string | undefined) ?? latest.doc.sourceUrl ?? null,
      source: 'gazette',
      history: rows.map((r) => ({
        examYear: r.examYear,
        semester: r.semester,
        status: r.doc.status ?? null,
        gpa: r.doc.gpa ?? null,
        subjects: r.doc.subjects ?? [],
        publishedAt: r.publishedAt ? r.publishedAt.toISOString() : null,
        sourceUrl: (fileMap.get(String(r.doc.resultFileId))?.sourceUrl as string | undefined) ?? r.doc.sourceUrl ?? null,
      })),
    });
  }

  /* ---- Cumulative gpa-map overlay (institute-wise result books) ----
   * One line per student covers ALL semesters: `gpaN: 3.33` or `gpaN: ref`.
   * The map's own exam semester is the record itself; every EARLIER key is
   * surfaced here. A newer cumulative book supersedes an older dedicated
   * gazette of the same semester; the board prints no per-semester year on
   * the cumulative line, so those entries keep examYear null — honest, not
   * invented. */
  const cumulativeDocs = docs
    .filter((d) => d.semesterGpas && typeof d.semesterGpas === 'object' && Object.keys(d.semesterGpas).length > 0)
    .sort((a, b) => {
      const oa = String(a.resultFileId); const ob = String(b.resultFileId);
      return oa < ob ? 1 : oa > ob ? -1 : 0; // newest book first
    });
  for (const cum of cumulativeDocs) {
    const cumOrder = String(cum.resultFileId);
    const cumFile = fileMap.get(String(cum.resultFileId));
    const curriculum = cum.curriculumSlug ?? (cumFile?.curriculumSlug as string | undefined) ?? null;
    const map = cum.semesterGpas as Record<string, number | string | null>;
    const ownSem = cum.examSemester ?? cum.semester ?? (cumFile?.semester as number | undefined) ?? null;
    const publishedAt = ((cumFile as { createdAt?: Date } | undefined)?.createdAt) ?? cum.createdAt ?? null;
    const publishedIso = publishedAt ? publishedAt.toISOString() : null;
    const sourceUrl = (cumFile?.sourceUrl as string | undefined) ?? cum.sourceUrl ?? null;
    const entries = Object.entries(map)
      .map(([k, v]) => ({ sem: parseInt(k.replace(/^gpa/, ''), 10), v }))
      .filter((e) => Number.isFinite(e.sem) && e.sem >= 1);
    for (const { sem, v } of entries) {
      if (ownSem !== null && sem === ownSem) continue; // the record itself covers its exam semester
      const key = `${curriculum ?? ''}|${sem}`;
      const status = typeof v === 'number' ? 'pass' : v === 'ref' ? 'referred' : v === 'fail' ? 'fail' : 'unknown';
      const gpa = typeof v === 'number' ? v : null;
      const existing = semesters.find((s) => s.key === key);
      if (existing) {
        // Latest official book wins — but ONLY when this cumulative sheet is
        // newer than the newest dedicated gazette for that semester.
        if (cumOrder > (newestDedicatedOrder.get(key) ?? '')) {
          // Subjects pending per the older dedicated sheet now count as cleared
          // (the newer book shows the semester passed / no longer pending).
          existing.clearedSubjects = [...new Set([...existing.clearedSubjects, ...existing.pendingSubjects])];
          existing.pendingSubjects = [];
          existing.status = status;
          existing.gpa = gpa;
          existing.examYear = null;
          existing.publishedAt = publishedIso;
          existing.sourceUrl = sourceUrl;
          existing.source = 'cumulative';
          newestDedicatedOrder.set(key, cumOrder);
        }
      } else {
        semesters.push({
          key,
          curriculumSlug: curriculum,
          semester: sem,
          examYear: null,
          status,
          gpa,
          cgpa: null,
          institute: null,
          technology: null,
          subjects: [],
          pendingSubjects: [],
          clearedSubjects: [],
          publishedAt: publishedIso,
          sourceUrl,
          source: 'cumulative',
          history: [],
        });
        newestDedicatedOrder.set(key, cumOrder); // older cumulative docs must not override this
      }
    }
    // The board's `ref_sub:` list names the student's still-unpassed subjects
    // even when the exam semester itself passed — feed the top badge with it.
    if (entries.some((e) => typeof e.v !== 'number')) {
      for (const s of cum.subjects ?? []) {
        const code = String((s as { code?: string }).code ?? '');
        if (code) pendingAll.add(code);
      }
    }
  }

  // Top-level pending = what the NEWEST view of every semester says, plus the
  // cumulative book's outstanding ref_sub codes. Older sheets that a newer
  // book superseded no longer count as pending.
  for (const s of semesters) {
    for (const code of s.pendingSubjects) pendingAll.add(code);
  }

  semesters.sort((a, b) => (a.semester ?? 0) - (b.semester ?? 0));
  return {
    roll,
    name: docs.find((d) => d.name)?.name ?? null,
    curriculumSlug: semesters.find((s) => s.curriculumSlug)?.curriculumSlug ?? null,
    institute: docs.find((d) => d.institute)?.institute ?? null,
    semesters,
    yetToPassCodes: [...pendingAll].sort(),
    yetToPassCount: pendingAll.size,
  };
}

export async function searchMeta() {
  const curriculums = await BtebCurriculum.find({ deletedAt: null })
    .sort({ slug: 1 })
    .select({ slug: 1, name: 1, _id: 0 })
    .lean();
  const years = await BtebResultFile.distinct('examYear', { deletedAt: null, examYear: { $ne: null } });
  return {
    curriculums: curriculums.map((c) => ({ slug: c.slug, name: c.name })),
    examYears: (years as number[]).sort((a, b) => b - a),
  };
}
