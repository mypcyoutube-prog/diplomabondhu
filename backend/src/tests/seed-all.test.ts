// End-to-end test of the one-command full-database seed: simulates the user
// wiping the entire database (empty cluster) and running seed-all exactly as
// documented, then verifies every collection really received its data and
// that re-running is idempotent.
import { MongoMemoryServer } from 'mongodb-memory-server';
import request from 'supertest';
import { afterAll, beforeAll, beforeEach, describe, expect, it } from 'vitest';
import mongoose from 'mongoose';
import { existsSync } from 'node:fs';
import path from 'node:path';
import { createApp } from '../app';
import { runSeedAll } from '../scripts/seed-all';
import { testEnv } from './setup';
import { User } from '../models/user.model';
import { BtebSubject } from '../models/bteb-subject.model';
import { QuickAccessItem } from '../models/quick-access-item.model';
import { StudyResourceCategory } from '../models/study-resource-category.model';
import { Announcement } from '../models/announcement.model';
import { Exam } from '../models/exam.model';
import { CommunityPost } from '../models/community-post.model';
import { StudyMaterial } from '../models/study-material.model';
import { Banner } from '../models/banner.model';

let mongo: MongoMemoryServer;
const app = createApp(testEnv);

beforeAll(async () => {
  mongo = await MongoMemoryServer.create();
  // Simulate a fresh environment the script's loadEnv() will read.
  process.env.MONGODB_URI = mongo.getUri();
  process.env.JWT_ACCESS_SECRET = testEnv.JWT_ACCESS_SECRET;
  process.env.JWT_REFRESH_SECRET = testEnv.JWT_REFRESH_SECRET;
  process.env.RESULTS_DB = testEnv.RESULTS_DB;
  process.env.RESULT_SERVICE_URL = testEnv.RESULT_SERVICE_URL;
  process.env.RESULT_SERVICE_TOKEN = testEnv.RESULT_SERVICE_TOKEN;
  // Connect the shared default connection so the hooks below can query it;
  // runSeedAll's own mongoose.connect() reuses this same URI connection.
  await mongoose.connect(mongo.getUri());
});

afterAll(async () => {
  await mongoose.disconnect();
  if (mongo) await mongo.stop();
});

beforeEach(async () => {
  // Truly empty database before each test — user's wipe scenario.
  const collections = (await mongoose.connection.db?.collections()) ?? [];
  for (const c of collections) await c.deleteMany({});
  const results = mongoose.connection.useDb(testEnv.RESULTS_DB, { useCache: true });
  for (const name of ['records', 'exams']) await results.collection(name).deleteMany({});
});

// The master seed file is git-ignored (user's own data never lives in the
// repo), so these tests only run where the file exists locally.
const seedFile = path.resolve(process.cwd(), 'data', 'full-database-seed.json');
const describeIfSeedFile = existsSync(seedFile) ? describe : describe.skip;

describeIfSeedFile('seed-all on a completely empty database', () => {
  it('refuses to run without admin credentials when the database is empty', async () => {
    await expect(runSeedAll({ adminEmail: 'admin@d.com', adminPassword: 'short' })).rejects.toThrow(/no admin/i);
  });

  it('creates admin, subjects, home content, materials, banners and results in one run', async () => {
    const summary = await runSeedAll({ adminEmail: 'admin@d.com', adminPassword: 'AdminPass123', adminName: 'Main Admin' });

    expect(summary.admins).toBe(1);
    expect(summary.subjects).toBe(3755); // ops; unique docs below
    expect(summary.quickAccess).toBe(6);
    expect(summary.studyResources).toBe(4);
    expect(summary.notices).toBe(1);
    expect(summary.exams).toBe(1);
    expect(summary.posts).toBe(1);
    expect(summary.materials).toBe(5);
    expect(summary.banners).toBe(1);
    expect(summary.resultRecords).toBe(1);

    expect(await User.countDocuments({ role: 'admin' })).toBe(1);
    // 3,755 source rows collapse to 3,713 unique (regulation+tech+semester+code) keys
    expect(await BtebSubject.countDocuments()).toBe(3713);
    expect(await BtebSubject.countDocuments({ regulation: 2016 })).toBe(1580);
    expect(await BtebSubject.countDocuments({ regulation: 2022 })).toBe(2133);
    expect(await QuickAccessItem.countDocuments()).toBe(6);
    expect(await StudyResourceCategory.countDocuments()).toBe(4);
    expect(await Announcement.countDocuments()).toBe(1);
    expect(await Exam.countDocuments()).toBe(1);
    expect(await CommunityPost.countDocuments()).toBe(1);
    expect(await StudyMaterial.countDocuments()).toBe(5);
    expect(await Banner.countDocuments({ status: 'draft' })).toBe(1);

    const db = mongoose.connection.useDb(testEnv.RESULTS_DB, { useCache: true });
    expect(await db.collection('records').countDocuments({ examId: 'demo-result-2026' })).toBe(1);
    const exam = await db.collection('exams').findOne({ examId: 'demo-result-2026' });
    expect(exam?.recordCount).toBe(1);
    const settings = await mongoose.connection.collection('appsettings').findOne({});
    expect(settings?.resultDisplay?.enabled).toBe(true);

    // The seeded admin can actually log in.
    const login = await request(app).post('/api/v1/auth/login')
      .send({ email: 'admin@d.com', password: 'AdminPass123' });
    expect(login.status).toBe(200);
    expect(login.body.data.user.role).toBe('admin');
  }, 120000);

  it('is idempotent — a second run creates nothing new', async () => {
    await runSeedAll({ adminEmail: 'admin@d.com', adminPassword: 'AdminPass123' });
    const second = await runSeedAll({ adminEmail: 'admin@d.com', adminPassword: 'AdminPass123' });

    expect(second.admins).toBe(0);
    expect(second.quickAccess).toBe(0);
    expect(second.studyResources).toBe(0);
    expect(second.notices).toBe(0);
    expect(second.exams).toBe(0);
    expect(second.posts).toBe(0);
    expect(second.materials).toBe(0);
    expect(second.banners).toBe(0);

    expect(await User.countDocuments({ role: 'admin' })).toBe(1);
    expect(await BtebSubject.countDocuments()).toBe(3713);
    expect(await QuickAccessItem.countDocuments()).toBe(6);
    expect(await StudyMaterial.countDocuments()).toBe(5);
    expect(await Banner.countDocuments()).toBe(1);
  }, 120000);
});
