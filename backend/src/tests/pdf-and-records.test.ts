import request from 'supertest';
import { afterAll, beforeAll, beforeEach, describe, expect, it } from 'vitest';
import { createApp } from '../app';
import { clearDb, startMongo, stopMongo, testEnv } from './setup';
import { User } from '../models/user.model';
import bcrypt from 'bcryptjs';
import mongoose from 'mongoose';

const app = createApp(testEnv);

beforeAll(async () => { await startMongo(); });
beforeEach(async () => {
  await clearDb();
  const results = mongoose.connection.useDb(testEnv.RESULTS_DB, { useCache: true });
  for (const name of ['records', 'exams']) await results.collection(name).deleteMany({});
});
afterAll(async () => { await stopMongo(); });

async function adminToken(): Promise<string> {
  const existing = await User.findOne({ email: 'admin@d.com' });
  if (!existing) {
    await User.create({
      name: 'Main Admin', email: 'admin@d.com',
      passwordHash: await bcrypt.hash('AdminPass123', 4), role: 'admin'
    });
  }
  const res = await request(app).post('/api/v1/auth/login')
    .send({ email: 'admin@d.com', password: 'AdminPass123' });
  return res.body.data.accessToken;
}

const VALID_PDF = Buffer.from('%PDF-1.4\n1 0 obj\nendobj\n%%EOF\n');
const NOT_PDF = Buffer.from('PK\x03\x04 not a pdf');

describe('PDF direct upload (GridFS) and stream', () => {
  it('requires CONTENT_MANAGE permission (student 403)', async () => {
    await request(app).post('/api/v1/auth/register')
      .send({ name: 'Student One', email: 'stu@d.com', password: 'Password123' });
    const st = (await request(app).post('/api/v1/auth/login')
      .send({ email: 'stu@d.com', password: 'Password123' })).body.data.accessToken;

    const res = await request(app).post('/api/v1/materials/admin/materials/upload')
      .set('Authorization', `Bearer ${st}`)
      .set('Content-Type', 'application/pdf')
      .send(VALID_PDF);
    expect(res.status).toBe(403);
  });

  it('rejects non-PDF payloads and wrong content type', async () => {
    const at = await adminToken();

    const notPdf = await request(app).post('/api/v1/materials/admin/materials/upload')
      .set('Authorization', `Bearer ${at}`)
      .set('Content-Type', 'application/pdf')
      .send(NOT_PDF);
    expect(notPdf.status).toBe(400);
    expect(notPdf.body.error.code).toBe('VALIDATION_ERROR');

    const wrongType = await request(app).post('/api/v1/materials/admin/materials/upload')
      .set('Authorization', `Bearer ${at}`)
      .set('Content-Type', 'application/json')
      .send('{"x":1}');
    expect(wrongType.status).toBe(400);
  });

  it('uploads a valid PDF, returns the file URL, and streams it back', async () => {
    const at = await adminToken();

    const upload = await request(app).post('/api/v1/materials/admin/materials/upload?filename=Chapter%201.pdf')
      .set('Authorization', `Bearer ${at}`)
      .set('Content-Type', 'application/pdf')
      .send(VALID_PDF);
    expect(upload.status).toBe(201);
    expect(upload.body.data.fileName).toBe('Chapter 1.pdf');
    expect(upload.body.data.sizeBytes).toBe(VALID_PDF.length);
    const fileUrl = upload.body.data.fileUrl as string;
    const fileId = upload.body.data.fileId as string;
    expect(fileUrl).toBe(`/materials/files/${fileId}`);
    expect(fileId).toMatch(/^[0-9a-f]{24}$/);

    const stream = await request(app).get(`/api/v1${fileUrl}`);
    expect(stream.status).toBe(200);
    expect(stream.headers['content-type']).toBe('application/pdf');
    expect(Buffer.compare(stream.body as Buffer, VALID_PDF)).toBe(0);

    const missing = await request(app).get('/api/v1/materials/files/' + 'a'.repeat(24));
    expect(missing.status).toBe(404);
  });

  it('accepts the uploaded relative fileUrl in material create', async () => {
    const at = await adminToken();
    const upload = await request(app).post('/api/v1/materials/admin/materials/upload?filename=note.pdf')
      .set('Authorization', `Bearer ${at}`)
      .set('Content-Type', 'application/pdf')
      .send(VALID_PDF);
    const fileUrl = upload.body.data.fileUrl as string;

    const created = await request(app).post('/api/v1/materials/admin/materials')
      .set('Authorization', `Bearer ${at}`)
      .send({ type: 'note', title: 'Uploaded Note', payload: { fileUrl } });
    expect(created.status).toBe(201);
    expect(created.body.data.item.payload.fileUrl).toBe(fileUrl);

    const rejected = await request(app).post('/api/v1/materials/admin/materials')
      .set('Authorization', `Bearer ${at}`)
      .send({ type: 'note', title: 'Bad Path Note', payload: { fileUrl: '/materials/files/zzz' } });
    expect(rejected.status).toBe(400);
  });
});

describe('Results records admin management', () => {
  async function seedRecord(overrides: Record<string, unknown> = {}) {
    const doc = {
      examId: 'eng-7th-2022reg-2026',
      roll: '410123',
      name: 'Test Student',
      registrationNo: '123456789',
      gpa: 3.5,
      cgpa: 3.6,
      status: 'pass',
      examSemester: 7,
      ...overrides
    };
    const res = await mongoose.connection.useDb(testEnv.RESULTS_DB, { useCache: true })
      .collection('records').insertOne(doc);
    await mongoose.connection.useDb(testEnv.RESULTS_DB, { useCache: true })
      .collection('exams').updateOne(
        { examId: doc.examId },
        { $setOnInsert: { examId: doc.examId, recordCount: 1, checkCount: 0 } },
        { upsert: true }
      );
    return String(res.insertedId);
  }

  it('requires admin auth for records endpoints', async () => {
    await request(app).post('/api/v1/auth/register')
      .send({ name: 'Student One', email: 'stu@d.com', password: 'Password123' });
    const st = (await request(app).post('/api/v1/auth/login')
      .send({ email: 'stu@d.com', password: 'Password123' })).body.data.accessToken;

    const list = await request(app).get('/api/v1/results/admin/records').set('Authorization', `Bearer ${st}`);
    expect(list.status).toBe(403);
    const anon = await request(app).get('/api/v1/results/admin/records');
    expect(anon.status).toBe(401);
  });

  it('lists records filtered by examId and roll', async () => {
    const at = await adminToken();
    await seedRecord();
    await seedRecord({ roll: '410999', examId: 'eng-8th-2022reg-2026' });

    const all = await request(app).get('/api/v1/results/admin/records').set('Authorization', `Bearer ${at}`);
    expect(all.status).toBe(200);
    expect(all.body.data.items).toHaveLength(2);

    const byExam = await request(app).get('/api/v1/results/admin/records?examId=eng-8th-2022reg-2026').set('Authorization', `Bearer ${at}`);
    expect(byExam.body.data.items).toHaveLength(1);
    expect(byExam.body.data.items[0].roll).toBe('410999');

    const byRoll = await request(app).get('/api/v1/results/admin/records?roll=410123').set('Authorization', `Bearer ${at}`);
    expect(byRoll.body.data.items).toHaveLength(1);
    expect(byRoll.body.meta.total).toBe(1);
  });

  it('updates a record and writes an audit log', async () => {
    const at = await adminToken();
    const id = await seedRecord();

    const res = await request(app).patch(`/api/v1/results/admin/records/${id}`)
      .set('Authorization', `Bearer ${at}`)
      .send({ name: 'Corrected Name', cgpa: 3.75 });
    expect(res.status).toBe(200);
    expect(res.body.data.item.name).toBe('Corrected Name');
    expect(res.body.data.item.cgpa).toBe(3.75);
    expect(res.body.data.item.examId).toBe('eng-7th-2022reg-2026');

    const audits = await mongoose.connection.collection('auditlogs').find({ action: 'results.record.updated' }).toArray();
    expect(audits).toHaveLength(1);
    expect(audits[0].after).toEqual({ name: 'Corrected Name', cgpa: 3.75 });
  });

  it('rejects invalid patch bodies and unknown record ids', async () => {
    const at = await adminToken();
    const id = await seedRecord();

    const bad = await request(app).patch(`/api/v1/results/admin/records/${id}`)
      .set('Authorization', `Bearer ${at}`)
      .send({ cgpa: 99 });
    expect(bad.status).toBe(400);

    const empty = await request(app).patch(`/api/v1/results/admin/records/${id}`)
      .set('Authorization', `Bearer ${at}`)
      .send({});
    expect(empty.status).toBe(400);

    const missing = await request(app).patch(`/api/v1/results/admin/records/${'b'.repeat(24)}`)
      .set('Authorization', `Bearer ${at}`)
      .send({ name: 'Nobody' });
    expect(missing.status).toBe(404);
  });

  it('deletes a record, decrements exam recordCount, and audits', async () => {
    const at = await adminToken();
    const id = await seedRecord();

    const res = await request(app).delete(`/api/v1/results/admin/records/${id}`)
      .set('Authorization', `Bearer ${at}`);
    expect(res.status).toBe(200);
    expect(res.body.data.deleted).toBe(true);

    const db = mongoose.connection.useDb(testEnv.RESULTS_DB, { useCache: true });
    expect(await db.collection('records').countDocuments({})).toBe(0);
    const exam = await db.collection('exams').findOne({ examId: 'eng-7th-2022reg-2026' });
    expect(exam?.recordCount).toBe(0);

    const again = await request(app).delete(`/api/v1/results/admin/records/${id}`)
      .set('Authorization', `Bearer ${at}`);
    expect(again.status).toBe(404);

    const audits = await mongoose.connection.collection('auditlogs').find({ action: 'results.record.deleted' }).toArray();
    expect(audits).toHaveLength(1);
  });
});
