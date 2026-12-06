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
