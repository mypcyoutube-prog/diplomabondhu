import request from 'supertest';
import bcrypt from 'bcryptjs';
import { afterAll, beforeAll, beforeEach, describe, expect, it } from 'vitest';
import { createApp } from '../app';
import { clearDb, startMongo, stopMongo, testEnv } from './setup';
import { User } from '../models/user.model';
import { BtebResultFile } from '../models/bteb-result-file.model';
import { BtebResultRecord } from '../models/bteb-result-record.model';

const app = createApp({ ...testEnv });

beforeAll(async () => { await startMongo(); });
beforeEach(async () => { await clearDb(); });
afterAll(async () => { await stopMongo(); });

async function studentToken(): Promise<string> {
  await User.create({
    name: 'Test Student', email: 'student@d.com',
    passwordHash: await bcrypt.hash('StudentPass123', 4), role: 'student', status: 'active'
  });
  const res = await request(app).post('/api/v1/auth/login')
    .send({ email: 'student@d.com', password: 'StudentPass123' });
  return res.body.data.accessToken as string;
}

async function seedGazetteData() {
  const file = await BtebResultFile.create({
    sourceUrl: 'https://objectstorage.example.com/gazette-2026.pdf',
    sha256: 'f'.repeat(64),
    resultType: 'regular', status: 'processed', recordCount: 3
  });
  await BtebResultRecord.create([
    { resultFileId: file._id, roll: '268805', gpa: 3.5, status: 'pass', institute: 'Greenland Institute' },
    { resultFileId: file._id, roll: '268806', status: 'fail', subjects: [{ code: '12111', grade: 'F' }] },
    { resultFileId: file._id, roll: '150099', status: 'pass', gpa: 4.0 }
  ]);
  return file;
}

describe('BTEB official result search (Phase D)', () => {
  it('requires an authenticated account', async () => {
    const res = await request(app).get('/api/v1/bteb/search').query({ roll: '268805' });
    expect(res.status).toBe(401);
  });

  it('returns official records for a roll with real exam metadata', async () => {
    const file = await seedGazetteData();
    const token = await studentToken();
    const res = await request(app)
      .get('/api/v1/bteb/search').set('Authorization', `Bearer ${token}`)
      .query({ roll: '268805' });
    expect(res.status).toBe(200);
    expect(res.body.data.items).toHaveLength(1);
    const hit = res.body.data.items[0];
    expect(hit.roll).toBe('268805');
    expect(hit.gpa).toBe(3.5);
    expect(hit.exam.sourceUrl).toBe(file.sourceUrl);
    expect(hit.exam.resultType).toBe('regular');
  });

  it('filters by registration number when provided', async () => {
    const file = await seedGazetteData();
    await BtebResultRecord.create({
      resultFileId: file._id, roll: '268805', registrationNo: '1500983021', status: 'pass', gpa: 3.75
    });
    const token = await studentToken();
    const res = await request(app)
      .get('/api/v1/bteb/search').set('Authorization', `Bearer ${token}`)
      .query({ roll: '268805', registrationNo: '1500983021' });
    expect(res.status).toBe(200);
    expect(res.body.data.items).toHaveLength(1);
    expect(res.body.data.items[0].gpa).toBe(3.75);
  });

  it('returns an empty honest result for an unknown roll', async () => {
    await seedGazetteData();
    const token = await studentToken();
    const res = await request(app)
      .get('/api/v1/bteb/search').set('Authorization', `Bearer ${token}`)
      .query({ roll: '000000' });
    expect(res.status).toBe(200);
    expect(res.body.data.items).toHaveLength(0);
    expect(res.body.meta.total).toBe(0);
  });

  it('rejects a missing roll with 400', async () => {
    const token = await studentToken();
    const res = await request(app)
      .get('/api/v1/bteb/search').set('Authorization', `Bearer ${token}`);
    expect(res.status).toBe(400);
  });

  it('meta returns DB-backed curriculums and exam years only', async () => {
    const token = await studentToken();
    const empty = await request(app)
      .get('/api/v1/bteb/meta').set('Authorization', `Bearer ${token}`);
    expect(empty.status).toBe(200);
    expect(empty.body.data.curriculums).toEqual([]);
    expect(empty.body.data.examYears).toEqual([]);
  });
});
