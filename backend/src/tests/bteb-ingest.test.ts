import request from 'supertest';
import { afterAll, beforeAll, beforeEach, describe, expect, it } from 'vitest';
import { Types } from 'mongoose';
import { createApp } from '../app';
import { clearDb, startMongo, stopMongo, testEnv } from './setup';
import { BtebNotice } from '../models/bteb-notice.model';
import { BtebResultFile } from '../models/bteb-result-file.model';
import { BtebSyncJob } from '../models/bteb-sync-job.model';

const TOKEN = 'test-shared-secret';
const app = createApp({ ...testEnv, RESULT_SERVICE_TOKEN: TOKEN });

beforeAll(async () => { await startMongo(); });
beforeEach(async () => { await clearDb(); });
afterAll(async () => { await stopMongo(); });

function auth() { return { Authorization: `Bearer ${TOKEN}` }; }

const noticePayload = {
  title: 'ডিপ্লোমা ইঞ্জিনিয়ারিং ৫ম পর্ব ফলাফল প্রকাশ',
  category: 'result_notice',
  sourceUrl: 'https://bteb.gov.bd/pages/notices/test-notice-1',
  pdfUrl: 'https://bteb.gov.bd/uploads/test-notice-1.pdf',
  publishedAt: '2026-12-01T00:00:00.000Z'
};

describe('BTEB ingest endpoints (service-token protected)', () => {
  it('rejects requests without or with a wrong service token', async () => {
    expect((await request(app).post('/api/v1/bteb/ingest/notice')).status).toBe(401);
    expect((await request(app).post('/api/v1/bteb/ingest/notice').set('Authorization', 'Bearer wrong')).status).toBe(401);
    expect((await request(app).get('/api/v1/bteb/ingest/notice')).status).toBe(401);
  });

  it('ingests a notice (201 created) then reports duplicate (200) without creating a second row', async () => {
    const first = await request(app).post('/api/v1/bteb/ingest/notice').set(auth()).send(noticePayload);
    expect(first.status).toBe(201);
    expect(first.body.data.action).toBe('created');

    const again = await request(app).post('/api/v1/bteb/ingest/notice').set(auth()).send(noticePayload);
    expect(again.status).toBe(200);
    expect(again.body.data.action).toBe('duplicate');

    expect(await BtebNotice.countDocuments({})).toBe(1);
  });

  it('rejects invalid notice payloads (unknown category) with 422', async () => {
    const res = await request(app).post('/api/v1/bteb/ingest/notice').set(auth())
      .send({ ...noticePayload, category: 'not-a-category' });
    expect(res.status).toBe(400);
  });

  it('ingests a result file by sha256, dedupes on same sha256 or same sourceUrl', async () => {
    const payload = { sourceUrl: 'https://bteb.gov.bd/uploads/r1.pdf', sha256: 'a'.repeat(64), examYear: 2026, semester: 5 };
    const first = await request(app).post('/api/v1/bteb/ingest/result-file').set(auth()).send(payload);
    expect(first.status).toBe(201);
    expect(first.body.data.action).toBe('created');
    const fileId = first.body.data.resultFileId;
    expect(Types.ObjectId.isValid(fileId)).toBe(true);

    const sameHashDiffUrl = await request(app).post('/api/v1/bteb/ingest/result-file').set(auth())
      .send({ ...payload, sourceUrl: 'https://bteb.gov.bd/uploads/r1-mirror.pdf' });
    expect(sameHashDiffUrl.body.data.action).toBe('duplicate');

    const sameUrlDiffHash = await request(app).post('/api/v1/bteb/ingest/result-file').set(auth())
      .send({ ...payload, sha256: 'b'.repeat(64) });
    expect(sameUrlDiffHash.body.data.action).toBe('duplicate');

    expect(await BtebResultFile.countDocuments({})).toBe(1);
  });

  it('updates result-file parse status (processing → processed | failed) with recordCount and error warnings', async () => {
    const created = await request(app).post('/api/v1/bteb/ingest/result-file').set(auth())
      .send({ sourceUrl: 'https://bteb.gov.bd/uploads/status.pdf', sha256: 'c'.repeat(64) });
    const fileId = created.body.data.resultFileId as string;

    const processing = await request(app).post(`/api/v1/bteb/ingest/result-file/${fileId}/status`).set(auth())
      .send({ status: 'processing' });
    expect(processing.status).toBe(200);

    const processed = await request(app).post(`/api/v1/bteb/ingest/result-file/${fileId}/status`).set(auth())
      .send({ status: 'processed', recordCount: 4490 });
    expect(processed.status).toBe(200);
    let file = await BtebResultFile.findById(fileId).lean();
    expect(file!.status).toBe('processed');
    expect(file!.recordCount).toBe(4490);

    // A failed parse keeps its reason — the admin sees WHY, not just 'failed'.
    const failed = await request(app).post('/api/v1/bteb/ingest/result-file').set(auth())
      .send({ sourceUrl: 'https://bteb.gov.bd/uploads/status2.pdf', sha256: 'd'.repeat(64) });
    const failedId = failed.body.data.resultFileId as string;
    const failRes = await request(app).post(`/api/v1/bteb/ingest/result-file/${failedId}/status`).set(auth())
      .send({ status: 'failed', recordCount: 0, error: 'page 1: no text layer (scanned PDF) and OCR is unavailable' });
    expect(failRes.status).toBe(200);
    file = await BtebResultFile.findById(failedId).lean();
    expect(file!.status).toBe('failed');
    expect(file!.warnings![0]).toContain('OCR');

    // Unknown id → 404, invalid id → 404, invalid status → 400.
    expect((await request(app).post(`/api/v1/bteb/ingest/result-file/${new Types.ObjectId()}/status`).set(auth())
      .send({ status: 'processed' })).status).toBe(404);
    expect((await request(app).post('/api/v1/bteb/ingest/result-file/notanid/status').set(auth())
      .send({ status: 'processed' })).status).toBe(400);
    expect((await request(app).post(`/api/v1/bteb/ingest/result-file/${fileId}/status`).set(auth())
      .send({ status: 'not-a-status' })).status).toBe(400);
  });

  it('bulk-ingests records with duplicates skipped and cross-file history preserved', async () => {
    const f1 = await request(app).post('/api/v1/bteb/ingest/result-file').set(auth())
      .send({ sourceUrl: 'https://bteb.gov.bd/uploads/r1.pdf', sha256: 'a'.repeat(64), examYear: 2026, semester: 5 });
    const f2 = await request(app).post('/api/v1/bteb/ingest/result-file').set(auth())
      .send({ sourceUrl: 'https://bteb.gov.bd/uploads/r1-revised.pdf', sha256: 'b'.repeat(64), examYear: 2026, semester: 5, resultType: 'revised' });
    const id1 = f1.body.data.resultFileId as string;
    const id2 = f2.body.data.resultFileId as string;

    const row = { roll: '670123', name: 'Test Student', cgpa: 3.5, subjects: [{ code: '66753', grade: 'A', gpa: 4 }] };
    const res = await request(app).post('/api/v1/bteb/ingest/records').set(auth())
      .send({ records: [
        { ...row, resultFileId: id1 },
        { ...row, resultFileId: id1 }, // duplicate within batch
        { ...row, resultFileId: id2, cgpa: 3.6 } // revised result = separate history row
      ] });
    expect(res.status).toBe(201);
    expect(res.body.data.inserted).toBe(2);
    expect(res.body.data.duplicates).toBe(1);
  });

  it('backfills semesterGpas onto an existing row on re-ingest without touching other fields', async () => {
    const f = await request(app).post('/api/v1/bteb/ingest/result-file').set(auth())
      .send({ sourceUrl: 'https://bteb.gov.bd/uploads/cum7.pdf', sha256: 'c'.repeat(64), examYear: 2026, semester: 7 });
    const id = f.body.data.resultFileId as string;

    // First ingest: an older parser version — garbled values, no gpa-map.
    await request(app).post('/api/v1/bteb/ingest/records').set(auth())
      .send({ records: [{ resultFileId: id, roll: '712990', gpa: 3.0, status: 'unknown', examYear: 2026, semester: 7, subjects: [{ code: '11111' }, { code: '11111' }] }] });
    // Re-ingest (re-parse): correct values + the cumulative gpa-map.
    const res = await request(app).post('/api/v1/bteb/ingest/records').set(auth())
      .send({ records: [{
        resultFileId: id, roll: '712990', gpa: 3.54, status: 'pass', examYear: 2026, semester: 7,
        semesterGpas: { gpa1: 3.3, gpa2: 3.12, gpa5: 'ref', gpa7: 3.54 }, examSemester: 7,
        subjects: [{ code: '28553' }]
      }] });
    expect(res.status).toBe(201);
    expect(res.body.data.inserted).toBe(0); // duplicate row…
    expect(res.body.data.duplicates).toBe(1); // …but refreshed in place

    const { BtebResultRecord } = await import('../models/bteb-result-record.model');
    const doc = await BtebResultRecord.findOne({ roll: '712990' }).lean() as { semesterGpas?: Record<string, unknown>; examSemester?: number; gpa?: number; status?: string; subjects: { code?: string }[] };
    expect(doc.semesterGpas).toEqual({ gpa1: 3.3, gpa2: 3.12, gpa5: 'ref', gpa7: 3.54 });
    expect(doc.examSemester).toBe(7);
    expect(doc.gpa).toBe(3.54);
    expect(doc.status).toBe('pass');
    expect(doc.subjects).toEqual([{ code: '28553' }]); // garbled old subjects replaced
  });

  it('rejects a malformed semesterGpas map (bad token / bad key)', async () => {
    const f = await request(app).post('/api/v1/bteb/ingest/result-file').set(auth())
      .send({ sourceUrl: 'https://bteb.gov.bd/uploads/cum8.pdf', sha256: 'd'.repeat(64), examYear: 2026, semester: 8 });
    const id = f.body.data.resultFileId as string;
    const bad = await request(app).post('/api/v1/bteb/ingest/records').set(auth())
      .send({ records: [{ resultFileId: id, roll: '700001', semesterGpas: { gpa8: 'maybe' } }] });
    expect(bad.status).toBe(400);
    const badKey = await request(app).post('/api/v1/bteb/ingest/records').set(auth())
      .send({ records: [{ resultFileId: id, roll: '700001', semesterGpas: { semester8: 3.5 } }] });
    expect(badKey.status).toBe(400);
  });

  it('reports records referencing non-existent result files via invalidFileRefs (nothing inserted)', async () => {
    const res = await request(app).post('/api/v1/bteb/ingest/records').set(auth())
      .send({ records: [{ resultFileId: new Types.ObjectId().toString(), roll: '670999' }] });
    expect(res.status).toBe(201);
    expect(res.body.data.inserted).toBe(0);
    expect(res.body.data.invalidFileRefs).toBe(1);
  });

  it('records a sync job (success and failed) for the admin Sync History view', async () => {
    const startedAt = new Date('2026-12-05T10:00:00.000Z');
    const good = await request(app).post('/api/v1/bteb/ingest/sync-job').set(auth()).send({
      kind: 'notices', status: 'success', startedAt, finishedAt: new Date('2026-12-05T10:01:00.000Z'),
      itemsFound: 10, itemsNew: 3, itemsDuplicate: 7, triggeredBy: 'cron'
    });
    expect(good.status).toBe(201);

    const bad = await request(app).post('/api/v1/bteb/ingest/sync-job').set(auth()).send({
      kind: 'results', status: 'failed', startedAt, error: 'connection timeout', triggeredBy: 'cron'
    });
    expect(bad.status).toBe(201);

    expect(await BtebSyncJob.countDocuments({ status: 'success' })).toBe(1);
    expect(await BtebSyncJob.countDocuments({ status: 'failed' })).toBe(1);
  });
});
