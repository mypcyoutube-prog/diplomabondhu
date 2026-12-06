import request from 'supertest';
import bcrypt from 'bcryptjs';
import { afterAll, beforeAll, beforeEach, describe, expect, it } from 'vitest';
import { createApp } from '../app';
import { clearDb, startMongo, stopMongo, testEnv } from './setup';
import { User } from '../models/user.model';
import { BtebImportJob } from '../models/bteb-import-job.model';
import { BtebProcessingError } from '../models/bteb-processing-error.model';

const TOKEN = 'test-shared-secret';
const app = createApp({ ...testEnv, RESULT_SERVICE_TOKEN: TOKEN });

beforeAll(async () => { await startMongo(); });
beforeEach(async () => { await clearDb(); });
afterAll(async () => { await stopMongo(); });

function auth() { return { Authorization: `Bearer ${TOKEN}` }; }

async function createJob(): Promise<string> {
  await User.create({
    name: 'BTEB Admin', email: 'bteb-admin@d.com',
    passwordHash: await bcrypt.hash('AdminPass123', 4), role: 'admin'
  });
  const login = await request(app).post('/api/v1/auth/login')
    .send({ email: 'bteb-admin@d.com', password: 'AdminPass123' });
  const at = login.body.data.accessToken as string;
  const res = await request(app).post('/api/v1/bteb/admin/import-jobs')
    .set('Authorization', `Bearer ${at}`)
    .send({ kind: 'results', filters: {} });
  expect(res.status).toBe(201);
  return res.body.data.job._id as string;
}

describe('BTEB import engine endpoints (Phase C)', () => {
  it('import job progress endpoint requires the service token', async () => {
    expect((await request(app).post('/api/v1/bteb/ingest/import-job/000000000000000000000001/progress')).status).toBe(401);
    expect((await request(app).post('/api/v1/bteb/ingest/import-job/000000000000000000000001/progress').set('Authorization', 'Bearer wrong')).status).toBe(401);
  });

  it('returns 404 for progress on an unknown import job', async () => {
    const res = await request(app)
      .post('/api/v1/bteb/ingest/import-job/000000000000000000000001/progress')
      .set(auth())
      .send({ status: 'running' });
    expect(res.status).toBe(404);
  });

  it('records honest progress transitions and freezes completed jobs', async () => {
    const jobId = await createJob();
    expect(jobId).toBeTruthy();

    const start = await request(app)
      .post(`/api/v1/bteb/ingest/import-job/${jobId}/progress`).set(auth())
      .send({ status: 'running', totalItems: 10 });
    expect(start.status).toBe(200);
    expect(start.body.data.status).toBe('running');

    const progress = await request(app)
      .post(`/api/v1/bteb/ingest/import-job/${jobId}/progress`).set(auth())
      .send({ processedItems: 4, newItems: 3, duplicateItems: 1, cursor: 'abc123' });
    expect(progress.status).toBe(200);
    expect(progress.body.data.processedItems).toBe(4);

    const done = await request(app)
      .post(`/api/v1/bteb/ingest/import-job/${jobId}/progress`).set(auth())
      .send({ status: 'completed', processedItems: 10, finishedAt: new Date() });
    expect(done.status).toBe(200);
    expect(done.body.data.status).toBe('completed');

    const stale = await request(app)
      .post(`/api/v1/bteb/ingest/import-job/${jobId}/progress`).set(auth())
      .send({ processedItems: 99 });
    expect(stale.status).toBe(409);
  });

  it('accepts null error/finishedAt exactly as the live Python importer sends on run start', async () => {
    // Regression: the live importer sends { status: 'running', startedAt, error: null,
    // finishedAt: null } — null must clear stale values, not fail validation with 400.
    const jobId = await createJob();
    const running = await request(app)
      .post(`/api/v1/bteb/ingest/import-job/${jobId}/progress`).set(auth())
      .send({ status: 'running', startedAt: new Date().toISOString(), error: null, finishedAt: null });
    expect(running.status).toBe(200);
    expect(running.body.data.status).toBe('running');
    expect(running.body.data.error ?? null).toBeFalsy();

    const done = await request(app)
      .post(`/api/v1/bteb/ingest/import-job/${jobId}/progress`).set(auth())
      .send({ status: 'completed', error: null, finishedAt: new Date().toISOString() });
    expect(done.status).toBe(200);
    expect(done.body.data.status).toBe('completed');
    expect(done.body.data.error ?? null).toBeFalsy();
  });

  it('processing-error ingest persists real failures with stage and context', async () => {
    const jobId = await createJob();
    const res = await request(app).post('/api/v1/bteb/ingest/processing-error').set(auth())
      .send({
        stage: 'download',
        message: 'connection reset while downloading gazette',
        importJobId: jobId,
        payloadSnippet: 'https://objectstorage.example.com/x.pdf'
      });
    expect(res.status).toBe(201);
    expect(res.body.data.processingErrorId).toBeTruthy();
    expect(await BtebProcessingError.countDocuments({ stage: 'download', importJobId: jobId })).toBe(1);
  });

  it('rejects invalid processing-error payloads with 400', async () => {
    const res = await request(app).post('/api/v1/bteb/ingest/processing-error').set(auth())
      .send({ stage: 'not-a-stage', message: 'x' });
    expect(res.status).toBe(400);
  });

  it('persists the deepScan filter so the Python importer runs it', async () => {
    await createJob(); // creates the admin user
    const login = await request(app).post('/api/v1/auth/login')
      .send({ email: 'bteb-admin@d.com', password: 'AdminPass123' });
    const at = login.body.data.accessToken as string;
    const res = await request(app).post('/api/v1/bteb/admin/import-jobs')
      .set('Authorization', `Bearer ${at}`)
      .send({ kind: 'results', filters: { deepScan: true } });
    expect(res.status).toBe(201);
    expect(res.body.data.job.filters).toMatchObject({ deepScan: true });
  });

  it('persists the resultsPage filter so the Python importer walks the official results page', async () => {
    await createJob(); // creates the admin user
    const login = await request(app).post('/api/v1/auth/login')
      .send({ email: 'bteb-admin@d.com', password: 'AdminPass123' });
    const at = login.body.data.accessToken as string;
    const res = await request(app).post('/api/v1/bteb/admin/import-jobs')
      .set('Authorization', `Bearer ${at}`)
      .send({ kind: 'results', filters: { resultsPage: true } });
    expect(res.status).toBe(201);
    expect(res.body.data.job.filters).toMatchObject({ resultsPage: true });
  });
});
