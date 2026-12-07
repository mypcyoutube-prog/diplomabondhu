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

async function gazette(url: string, year: number, semester: number) {
  return BtebResultFile.create({
    sourceUrl: url,
    sha256: url.replace(/\W/g, '').padEnd(64, '0').slice(0, 64),
    resultType: 'regular', status: 'processed', recordCount: 1,
    curriculumSlug: 'diploma-in-engineering', examYear: year, semester
  });
}

describe('BTEB official marksheet (latest-per-semester + refer history)', () => {
  it('requires an authenticated account', async () => {
    const res = await request(app).get('/api/v1/bteb/marksheet/712990');
    expect(res.status).toBe(401);
  });

  it('groups per semester, newest gazette wins, older sheets stay in history', async () => {
    const f2023 = await gazette('https://gazette.example/2023-sem2.pdf', 2023, 2);
    const f2026 = await gazette('https://gazette.example/2026-sem2-correction.pdf', 2023, 2);
    const f2024 = await gazette('https://gazette.example/2024-sem3.pdf', 2024, 3);
    await BtebResultRecord.create([
      // sem-2 original: referred in three subjects
      { resultFileId: f2023._id, roll: '712990', curriculumSlug: 'diploma-in-engineering',
        examYear: 2023, semester: 2, status: 'referred', institute: 'TMSS Polytechnic',
        subjects: [{ code: '25921' }, { code: '26711' }, { code: '26811' }] },
      // sem-2 board-challenge correction: two of three cleared
      { resultFileId: f2026._id, roll: '712990', curriculumSlug: 'diploma-in-engineering',
        examYear: 2023, semester: 2, status: 'referred',
        subjects: [{ code: '26811' }] },
      // sem-3: still referred
      { resultFileId: f2024._id, roll: '712990', curriculumSlug: 'diploma-in-engineering',
        examYear: 2024, semester: 3, status: 'referred',
        subjects: [{ code: '25921' }, { code: '28533' }] }
    ]);
    const token = await studentToken();
    const res = await request(app)
      .get('/api/v1/bteb/marksheet/712990').set('Authorization', `Bearer ${token}`);
    expect(res.status).toBe(200);

    const ms = res.body.data;
    expect(ms.roll).toBe('712990');
    expect(ms.curriculumSlug).toBe('diploma-in-engineering');
    expect(ms.institute).toBe('TMSS Polytechnic');
    expect(ms.semesters).toHaveLength(2);

    const sem2 = ms.semesters.find((s: { semester: number }) => s.semester === 2);
    expect(sem2.examYear).toBe(2023);
    expect(sem2.subjects).toHaveLength(1); // correction wins: only 26811 pending
    expect(sem2.pendingSubjects).toEqual(['26811']);
    expect(sem2.clearedSubjects.sort()).toEqual(['25921', '26711']);
    expect(sem2.history).toHaveLength(2);
    expect(sem2.sourceUrl).toBe(f2026.sourceUrl); // newest gazette's source

    const sem3 = ms.semesters.find((s: { semester: number }) => s.semester === 3);
    expect(sem3.pendingSubjects.sort()).toEqual(['25921', '28533']);
    expect(sem3.clearedSubjects).toEqual([]);

    // honest "yet to pass" union: only still-referred codes
    expect(ms.yetToPassCodes.sort()).toEqual(['25921', '26811', '28533']);
    expect(ms.yetToPassCount).toBe(3);
  });

  it('a pass in the newest gazette clears pending subjects', async () => {
    const fOld = await gazette('https://gazette.example/2023-sem1.pdf', 2023, 1);
    const fNew = await gazette('https://gazette.example/2024-sem1-cor.pdf', 2023, 1);
    await BtebResultRecord.create([
      { resultFileId: fOld._id, roll: '900001', curriculumSlug: 'diploma-in-engineering',
        examYear: 2023, semester: 1, status: 'referred', subjects: [{ code: '11101' }] },
      { resultFileId: fNew._id, roll: '900001', curriculumSlug: 'diploma-in-engineering',
        examYear: 2023, semester: 1, status: 'pass', gpa: 3.4,
        subjects: [{ code: '11101', grade: 'B', gpa: 3.0 }] }
    ]);
    const token = await studentToken();
    const res = await request(app)
      .get('/api/v1/bteb/marksheet/900001').set('Authorization', `Bearer ${token}`);
    expect(res.status).toBe(200);
    const sem1 = res.body.data.semesters[0];
    expect(sem1.status).toBe('pass');
    expect(sem1.pendingSubjects).toEqual([]);
    expect(sem1.clearedSubjects).toEqual(['11101']);
    expect(res.body.data.yetToPassCount).toBe(0);
  });

  it('surfaces every semester from a newer cumulative gpa-map result book', async () => {
    // Roll 712990's real situation: dedicated sheets only exist for the
    // semesters where the student was referred; the newest institute-wise
    // book prints ALL semesters on one line.
    const f2023 = await gazette('https://gazette.example/2023-sem2.pdf', 2023, 2);
    const f2024 = await gazette('https://gazette.example/2024-sem3.pdf', 2024, 3);
    await BtebResultRecord.create([
      { resultFileId: f2023._id, roll: '712990', curriculumSlug: 'diploma-in-engineering',
        examYear: 2023, semester: 2, status: 'referred', institute: 'TMSS Polytechnic',
        subjects: [{ code: '25921' }, { code: '26711' }, { code: '26811' }] },
      { resultFileId: f2024._id, roll: '712990', curriculumSlug: 'diploma-in-engineering',
        examYear: 2024, semester: 3, status: 'referred',
        subjects: [{ code: '25921' }, { code: '28533' }] }
    ]);
    // The cumulative 7th-semester book, imported last (newest file order).
    const fCum = await gazette('https://gazette.example/2026-sem7-cumulative.pdf', 2026, 7);
    await BtebResultRecord.create({
      resultFileId: fCum._id, roll: '712990', curriculumSlug: 'diploma-in-engineering',
      examYear: 2026, semester: 7, status: 'pass', gpa: 3.54, institute: 'TMSS Polytechnic',
      examSemester: 7,
      semesterGpas: { gpa1: 3.3, gpa2: 3.12, gpa3: 3.33, gpa4: 3.18, gpa5: 'ref', gpa6: 3.45, gpa7: 3.54 },
      subjects: [{ code: '28553' }]
    });

    const token = await studentToken();
    const res = await request(app)
      .get('/api/v1/bteb/marksheet/712990').set('Authorization', `Bearer ${token}`);
    expect(res.status).toBe(200);
    const ms = res.body.data;

    type Sem = {
      status?: string | null; gpa?: number | null; examYear?: number | null;
      source?: string; pendingSubjects: string[]; clearedSubjects: string[];
      history: { examYear?: number | null }[];
    };
    // ALL seven semesters — not just the two with dedicated gazettes.
    const bySem = new Map<number, Sem>(ms.semesters.map((s: Sem & { semester: number }) => [s.semester, s]));
    expect(bySem.size).toBe(7);

    // Sem-2/3: the newer cumulative book supersedes the older referred sheets —
    // now passed with the book's GPA, old codes cleared, no year invented.
    const sem2 = bySem.get(2)!;
    expect(sem2.status).toBe('pass');
    expect(sem2.gpa).toBe(3.12);
    expect(sem2.examYear).toBeNull();
    expect(sem2.source).toBe('cumulative');
    expect(sem2.pendingSubjects).toEqual([]);
    expect(sem2.clearedSubjects.sort()).toEqual(['25921', '26711', '26811']);
    expect(sem2.history).toHaveLength(1); // the old referred sheet stays visible
    const sem3 = bySem.get(3)!;
    expect(sem3.status).toBe('pass');
    expect(sem3.gpa).toBe(3.33);
    expect(sem3.clearedSubjects.sort()).toEqual(['25921', '28533']);

    // Sem-5 is 'ref' in the book → honestly referred, no codes invented.
    const sem5 = bySem.get(5)!;
    expect(sem5.status).toBe('referred');
    expect(sem5.gpa).toBeNull();
    expect(sem5.pendingSubjects).toEqual([]);
    expect(sem5.source).toBe('cumulative');

    // Sem-7 is the book's own exam semester → a real gazette row.
    const sem7 = bySem.get(7)!;
    expect(sem7.status).toBe('pass');
    expect(sem7.gpa).toBe(3.54);
    expect(sem7.examYear).toBe(2026);
    expect(sem7.source).toBe('gazette');

    // The board's ref_sub list is the honest yet-to-pass badge source.
    expect(ms.yetToPassCodes).toEqual(['28553']);
    expect(ms.yetToPassCount).toBe(1);
  });

  it('a dedicated gazette NEWER than the cumulative book wins for its semester', async () => {
    const fCum = await gazette('https://gazette.example/2025-sem6-cumulative.pdf', 2025, 6);
    await BtebResultRecord.create({
      resultFileId: fCum._id, roll: '800001', curriculumSlug: 'diploma-in-engineering',
      examYear: 2025, semester: 6, status: 'pass', gpa: 3.4, examSemester: 6,
      semesterGpas: { gpa4: 'ref', gpa5: 3.2, gpa6: 3.4 }, subjects: []
    });
    // A correction gazette for sem-4 imported AFTER the cumulative book.
    const fCorr = await gazette('https://gazette.example/2026-sem4-correction.pdf', 2024, 4);
    await BtebResultRecord.create({
      resultFileId: fCorr._id, roll: '800001', curriculumSlug: 'diploma-in-engineering',
      examYear: 2024, semester: 4, status: 'pass', gpa: 3.9, subjects: []
    });

    const token = await studentToken();
    const res = await request(app)
      .get('/api/v1/bteb/marksheet/800001').set('Authorization', `Bearer ${token}`);
    expect(res.status).toBe(200);
    const bySem = new Map<number, { status?: string | null; gpa?: number | null; examYear?: number | null; source?: string }>(
      res.body.data.semesters.map((s: { semester: number; status?: string | null; gpa?: number | null; examYear?: number | null; source?: string }) => [s.semester, s]));
    // Sem-4: the newer dedicated correction keeps its real year and wins.
    const sem4 = bySem.get(4)!;
    expect(sem4.source).toBe('gazette');
    expect(sem4.examYear).toBe(2024);
    expect(sem4.gpa).toBe(3.9);
    // Sem-5 has no dedicated sheet → surfaced from the cumulative book.
    const sem5 = bySem.get(5)!;
    expect(sem5.source).toBe('cumulative');
    expect(sem5.gpa).toBe(3.2);
  });

  it('returns an empty honest marksheet for an unknown roll', async () => {
    const token = await studentToken();
    const res = await request(app)
      .get('/api/v1/bteb/marksheet/000000').set('Authorization', `Bearer ${token}`);
    expect(res.status).toBe(200);
    expect(res.body.data.semesters).toEqual([]);
    expect(res.body.data.yetToPassCount).toBe(0);
  });
});
