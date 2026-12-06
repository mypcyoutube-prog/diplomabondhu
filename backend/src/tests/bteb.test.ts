import request from 'supertest';
import bcrypt from 'bcryptjs';
import { afterAll, beforeAll, beforeEach, describe, expect, it } from 'vitest';
import { createApp } from '../app';
import { clearDb, startMongo, stopMongo, testEnv } from './setup';
import { User } from '../models/user.model';
import { BtebSource } from '../models/bteb-source.model';
import { BtebNotice } from '../models/bteb-notice.model';
import { BtebResultFile } from '../models/bteb-result-file.model';
import { BtebResultRecord } from '../models/bteb-result-record.model';
import { BtebImportJob } from '../models/bteb-import-job.model';

const app = createApp(testEnv);

beforeAll(async () => { await startMongo(); });
beforeEach(async () => { await clearDb(); });
afterAll(async () => { await stopMongo(); });

async function adminToken(): Promise<string> {
  await User.create({
    name: 'BTEB Admin', email: 'bteb-admin@d.com',
    passwordHash: await bcrypt.hash('AdminPass123', 4), role: 'admin'
  });
  const res = await request(app).post('/api/v1/auth/login')
    .send({ email: 'bteb-admin@d.com', password: 'AdminPass123' });
  return res.body.data.accessToken;
}

describe('BTEB admin CRUD (sources + curriculums)', () => {
  it('requires auth', async () => {
    const res = await request(app).get('/api/v1/bteb/admin/sources');
    expect(res.status).toBe(401);
  });

  it('creates, updates and soft-deletes a source; rejects duplicate name', async () => {
    const at = await adminToken();
    const created = await request(app).post('/api/v1/bteb/admin/sources')
      .set('Authorization', `Bearer ${at}`)
      .send({ name: 'BTEB Notices', kind: 'notices', baseUrl: 'https://bteb.gov.bd', listUrls: ['https://bteb.gov.bd/pages/notices'] });
    expect(created.status).toBe(201);
    const id = created.body.data.source._id;

    const updated = await request(app).patch(`/api/v1/bteb/admin/sources/${id}`)
      .set('Authorization', `Bearer ${at}`)
      .send({ checkIntervalMinutes: 60 });
    expect(updated.status).toBe(200);
    expect(updated.body.data.source.checkIntervalMinutes).toBe(60);

    const dup = await request(app).post('/api/v1/bteb/admin/sources')
      .set('Authorization', `Bearer ${at}`)
      .send({ name: 'BTEB Notices', kind: 'notices', baseUrl: 'https://bteb.gov.bd' });
    expect(dup.status).toBe(409);

    const del = await request(app).delete(`/api/v1/bteb/admin/sources/${id}`)
      .set('Authorization', `Bearer ${at}`);
    expect(del.status).toBe(200);
    const remaining = await BtebSource.countDocuments({ deletedAt: null });
    expect(remaining).toBe(0);
  });

  it('creates a curriculum and rejects a duplicate slug; lists sorted by slug', async () => {
    const at = await adminToken();
    for (const slug of ['diploma-in-engineering', 'diploma-in-textile']) {
      const res = await request(app).post('/api/v1/bteb/admin/curriculums')
        .set('Authorization', `Bearer ${at}`)
        .send({ slug, name: slug, semesters: [1, 2, 3, 4, 5, 6, 7, 8] });
      expect(res.status).toBe(201);
    }
    const dup = await request(app).post('/api/v1/bteb/admin/curriculums')
      .set('Authorization', `Bearer ${at}`)
      .send({ slug: 'diploma-in-engineering', name: 'Dup' });
    expect(dup.status).toBe(409);
    const list = await request(app).get('/api/v1/bteb/admin/curriculums')
      .set('Authorization', `Bearer ${at}`);
    expect(list.body.data.items.length).toBe(2);
    expect(list.body.data.items[0].slug).toBe('diploma-in-engineering');
  });
});

describe('BTEB notice moderation (admin publish/reject)', () => {
  it('admin can publish and reject an ingested notice; unknown id gets 404; invalid status gets 400', async () => {
    const at = await adminToken();
    const { ingestNotice } = await import('../modules/bteb/bteb.service');
    const { notice } = await ingestNotice({
      title: 'Result published notice',
      category: 'result_notice',
      sourceUrl: 'https://bteb.gov.bd/notices/moderation-test',
      pdfUrl: 'https://bteb.gov.bd/files/moderation-test.pdf'
    });
    const id = String(notice._id);

    const publish = await request(app).patch(`/api/v1/bteb/admin/notices/${id}/status`)
      .set('Authorization', `Bearer ${at}`)
      .send({ status: 'published' });
    expect(publish.status).toBe(200);
    expect(publish.body.data.notice.status).toBe('published');

    const reject = await request(app).patch(`/api/v1/bteb/admin/notices/${id}/status`)
      .set('Authorization', `Bearer ${at}`)
      .send({ status: 'rejected' });
    expect(reject.status).toBe(200);
    expect(reject.body.data.notice.status).toBe('rejected');

    const bad = await request(app).patch(`/api/v1/bteb/admin/notices/${id}/status`)
      .set('Authorization', `Bearer ${at}`)
      .send({ status: 'nope' });
    expect(bad.status).toBe(400);

    const missing = await request(app).patch('/api/v1/bteb/admin/notices/000000000000000000000000/status')
      .set('Authorization', `Bearer ${at}`)
      .send({ status: 'published' });
    expect(missing.status).toBe(404);

    const unauth = await request(app).patch(`/api/v1/bteb/admin/notices/${id}/status`)
      .send({ status: 'published' });
    expect(unauth.status).toBe(401);
  });
});

describe('BTEB ingest idempotency (no duplicates ever)', () => {
  it('ingesting the same notice twice creates it only once', async () => {
    const at = await adminToken();
    const payload = {
      title: 'Diploma in Engineering 7th Semester Result Published',
      category: 'result_notice',
      sourceUrl: 'https://bteb.gov.bd/notices/result-7th-2022',
      pdfUrl: 'https://bteb.gov.bd/files/result-7th-2022.pdf'
    };
    // Direct service-level ingest is used by the Python service path (Phase B);
    // here we verify via the model-level uniqueness + service behavior.
    const { ingestNotice } = await import('../modules/bteb/bteb.service');
    const first = await ingestNotice(payload);
    expect(first.action).toBe('created');
    const second = await ingestNotice(payload);
    expect(second.action).toBe('duplicate');
    const count = await BtebNotice.countDocuments({});
    expect(count).toBe(1);
    void at;
  });

  it('ingesting the same result file (same sha256 or sourceUrl) creates it only once', async () => {
    const { ingestResultFile } = await import('../modules/bteb/bteb.service');
    const payload = {
      sourceUrl: 'https://bteb.gov.bd/result/result_7th_irr_2022.pdf',
      sha256: 'a'.repeat(64),
      curriculumSlug: 'diploma-in-engineering',
      examYear: 2022,
      semester: 7,
      resultType: 'regular'
    };
    const first = await ingestResultFile(payload);
    expect(first.action).toBe('created');
    const second = await ingestResultFile({ ...payload, sha256: 'b'.repeat(64) });
    expect(second.action).toBe('duplicate'); // same sourceUrl
    const third = await ingestResultFile({ ...payload, sourceUrl: 'https://bteb.gov.bd/result/mirror.pdf' });
    expect(third.action).toBe('duplicate'); // same sha256
    expect(await BtebResultFile.countDocuments({})).toBe(1);
  });
});

describe('BTEB result records (history preserved, duplicates skipped)', () => {
  it('bulk ingests rows, skips (file, roll) duplicates, and keeps the same roll across two different files', async () => {
    const { ingestRecords } = await import('../modules/bteb/bteb.service');
    const fileA = await BtebResultFile.create({
      sourceUrl: 'https://bteb.gov.bd/r/regular.pdf', sha256: 'c'.repeat(64),
      curriculumSlug: 'diploma-in-engineering', examYear: 2022, semester: 7, status: 'processed'
    });
    const fileB = await BtebResultFile.create({
      sourceUrl: 'https://bteb.gov.bd/r/revised.pdf', sha256: 'd'.repeat(64),
      curriculumSlug: 'diploma-in-engineering', examYear: 2022, semester: 7,
      resultType: 'revised', status: 'processed'
    });

    const rows = [
      { resultFileId: String(fileA._id), roll: '672334', name: 'Student One', cgpa: 3.75, status: 'pass' },
      { resultFileId: String(fileA._id), roll: '672335', name: 'Student Two', cgpa: 3.5, status: 'pass' },
      { resultFileId: String(fileA._id), roll: '672334', name: 'Student One DUP', cgpa: 4 } // duplicate
    ];
    const res1 = await ingestRecords(rows);
    expect(res1.inserted).toBe(2);
    expect(res1.duplicates).toBe(1);

    // Same student on a revised sheet = a separate historical record, never an overwrite
    const res2 = await ingestRecords([
      { resultFileId: String(fileB._id), roll: '672334', name: 'Student One', cgpa: 3.8, status: 'pass' }
    ]);
    expect(res2.inserted).toBe(1);
    const all = await BtebResultRecord.find({ roll: '672334' });
    expect(all.length).toBe(2);

    // Records referencing a non-existent file are rejected wholesale
    const res3 = await ingestRecords([
      { resultFileId: '5f1f3e2b7c9d4e5f6a7b8c9d', roll: '672336' }
    ]);
    expect(res3.inserted).toBe(0);
    expect(res3.invalidFileRefs).toBe(1);
  });

  it('admin can browse records filtered by curriculum/year/roll', async () => {
    const at = await adminToken();
    const file = await BtebResultFile.create({
      sourceUrl: 'https://bteb.gov.bd/r/textile.pdf', sha256: 'e'.repeat(64),
      curriculumSlug: 'diploma-in-textile', examYear: 2023, semester: 5, status: 'processed'
    });
    await BtebResultRecord.create({ resultFileId: file._id, roll: '881001', curriculumSlug: 'diploma-in-textile', examYear: 2023, semester: 5, cgpa: 3.2, status: 'pass' });

    const res = await request(app).get('/api/v1/bteb/admin/records')
      .query({ curriculumSlug: 'diploma-in-textile', roll: '881001' })
      .set('Authorization', `Bearer ${at}`);
    expect(res.status).toBe(200);
    expect(res.body.data.items.length).toBe(1);
    expect(res.body.meta.total).toBe(1);
  });
});

describe('BTEB historical import jobs', () => {
  it('creates a job queued, pauses it, resumes it, and blocks changes after completion', async () => {
    const at = await adminToken();
    const created = await request(app).post('/api/v1/bteb/admin/import-jobs')
      .set('Authorization', `Bearer ${at}`)
      .send({ kind: 'results', filters: { curriculumSlug: 'diploma-in-engineering', examYear: 2022 } });
    expect(created.status).toBe(201);
    const id = created.body.data.job._id;

    const paused = await request(app).post(`/api/v1/bteb/admin/import-jobs/${id}/status`)
      .set('Authorization', `Bearer ${at}`).send({ status: 'paused' });
    expect(paused.body.data.job.status).toBe('paused');

    const resumed = await request(app).post(`/api/v1/bteb/admin/import-jobs/${id}/status`)
      .set('Authorization', `Bearer ${at}`).send({ status: 'running' });
    expect(resumed.body.data.job.status).toBe('running');
    expect(resumed.body.data.job.startedAt).toBeTruthy();

    const job = await BtebImportJob.findById(id);
    job!.status = 'completed';
    await job!.save();
    const afterComplete = await request(app).post(`/api/v1/bteb/admin/import-jobs/${id}/status`)
      .set('Authorization', `Bearer ${at}`).send({ status: 'paused' });
    expect(afterComplete.status).toBe(409);
  });
});
