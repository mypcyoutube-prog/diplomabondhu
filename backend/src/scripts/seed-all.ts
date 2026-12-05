// One-command full-database seed. Reads the SINGLE master data file
// backend/data/full-database-seed.json and, on a completely EMPTY database
// (e.g. after wiping the Atlas cluster), creates everything:
//
//   1. Admin account        (from CLI args, only when no admin exists)
//   2. BTEB subjects        (2016 + 2022 regulations — codes, names, credits…)
//   3. Home content         (quick access, study resources, demo notice/exam/post)
//   4. Study materials      (books/notes/questions/videos with your links)
//   5. Banners              (draft until you publish from Admin Panel)
//   6. Demo result records  (results_db + result display window)
//
//   npx ts-node src/scripts/seed-all.ts <admin-email> <admin-password-min-8> [name]
//   (admin args are only needed when the database has no admin yet)
// Safe to run repeatedly — existing documents are never overwritten.
import bcrypt from 'bcryptjs';
import mongoose from 'mongoose';
import { loadEnv } from '../config/env';
import { User } from '../models/user.model';
import { BtebSubject } from '../models/bteb-subject.model';
import { QuickAccessItem } from '../models/quick-access-item.model';
import { StudyResourceCategory } from '../models/study-resource-category.model';
import { Announcement } from '../models/announcement.model';
import { Exam } from '../models/exam.model';
import { CommunityPost } from '../models/community-post.model';
import { StudyMaterial } from '../models/study-material.model';
import { Banner } from '../models/banner.model';
import { writeAudit } from '../models/audit-log.model';
import { readFileSync } from 'node:fs';
import path from 'node:path';

interface SeedSubject {
  code: string;
  name: string;
  credit?: number | null;
  theoryMaxMarks?: number | null;
  practicalMaxMarks?: number | null;
  ppwTheory?: number | null;
  ppwPractical?: number | null;
  type?: string | null;
}

interface SeedSemester {
  semester: number;
  group?: { code: string; label: string } | null;
  subjects: SeedSubject[];
  optionalSubjects?: SeedSubject[];
}

interface SeedTechnology {
  slug: string;
  name: string;
  semesters: SeedSemester[];
}

interface SeedSubjectFile {
  regulation: number;
  technologies: SeedTechnology[];
}

interface SeedQuickItem {
  slug: string;
  titleEn: string;
  titleBn: string;
  icon: string;
  route: string;
  bgColor: string;
  fgColor: string;
  displayOrder: number;
}

interface SeedResourceItem {
  slug: string;
  titleEn: string;
  titleBn: string;
  icon: string;
  route: string;
  bgColor: string;
  fgColor: string;
  materialTypes: string[];
  displayOrder: number;
}

interface SeedMaterial {
  type: 'book' | 'note' | 'video' | 'past_question' | 'subject_material';
  title: string;
  titleBn?: string;
  description?: string;
  payload: Record<string, unknown>;
  status: 'draft' | 'published' | 'unpublished';
  downloadAllowed?: boolean;
  previewAllowed?: boolean;
}

interface SeedBanner {
  title: string;
  imageUrl: string;
  linkUrl?: string;
  ctaLabel?: string;
  status: 'draft' | 'published';
  priority?: number;
}

interface SeedRecord {
  roll: string;
  registrationNo?: string | null;
  name?: string | null;
  cgpa?: number | null;
  gpa?: number | null;
  examSemester?: number | null;
  status?: string | null;
}

export interface FullDatabaseSeedFile {
  admin: { email: string; password: string; name: string };
  subjects: Record<string, SeedSubjectFile>;
  home: {
    quickAccess: SeedQuickItem[];
    studyResources: SeedResourceItem[];
    demoNotice: { title: string; body: string; category: string };
    demoExam: { title: string; description: string; type: string; durationSec: number };
    demoCommunityPost: { title: string; body: string; tags: string[]; type: string };
  };
  materials: SeedMaterial[];
  banners: SeedBanner[];
  results: { examId: string; title: string; activateDisplayWindow?: boolean; records: SeedRecord[] };
}

function loadFullSeed(): FullDatabaseSeedFile {
  const file = path.resolve(process.cwd(), 'data', 'full-database-seed.json');
  return JSON.parse(readFileSync(file, 'utf-8')) as FullDatabaseSeedFile;
}

const PLACEHOLDER = /replace_me|replace_with/i;

export async function runSeedAll(overrides: {
  adminEmail?: string;
  adminPassword?: string;
  adminName?: string;
} = {}): Promise<Record<string, number>> {
  const env = loadEnv();
  const seed = loadFullSeed();
  await mongoose.connect(env.MONGODB_URI);
  console.log('Environment check: MONGODB_URI host =', new URL(env.MONGODB_URI.replace('mongodb://', 'http://')).host);

  const summary: Record<string, number> = { admins: 0, subjects: 0, quickAccess: 0, studyResources: 0, notices: 0, exams: 0, posts: 0, materials: 0, banners: 0, resultRecords: 0 };

  // ---- 1. Admin (only when the database has none) ----
  let admin = await User.findOne({ role: 'admin', status: 'active' });
  const email = overrides.adminEmail ?? seed.admin.email;
  const password = overrides.adminPassword ?? seed.admin.password;
  const name = overrides.adminName ?? seed.admin.name ?? 'Main Admin';

  if (!admin) {
    if (!email || !password || password.length < 8 || PLACEHOLDER.test(email) || PLACEHOLDER.test(password)) {
      throw new Error('Database has no admin. Provide admin credentials: npx ts-node src/scripts/seed-all.ts <email> <password-min-8> [name]');
    }
    const existingEmail = await User.findOne({ email: email.toLowerCase() });
    if (existingEmail) {
      throw new Error('A user with this email already exists but is not an active admin: ' + email);
    }
    const passwordHash = await bcrypt.hash(password, 12);
    admin = await User.create({ name, email: email.toLowerCase(), passwordHash, role: 'admin' });
    await writeAudit({ actorId: String(admin._id), action: 'admin.seeded', targetType: 'User', targetId: String(admin._id), after: { email: admin.email, role: 'admin' } });
    summary.admins++;
    console.log('Created admin account:', admin.email);
  } else {
    console.log('Admin already exists, using:', admin.email);
  }

  // ---- 2. BTEB subjects (upsert by regulation+technology+semester+code) ----
  for (const subjectFile of Object.values(seed.subjects ?? {})) {
    const ops: unknown[] = [];
    for (const tech of subjectFile.technologies ?? []) {
      for (const sem of tech.semesters ?? []) {
        for (const s of [...(sem.subjects ?? []), ...(sem.optionalSubjects ?? [])]) {
          ops.push({
            replaceOne: {
              filter: {
                regulation: subjectFile.regulation,
                technologySlug: tech.slug.toLowerCase(),
                semester: sem.semester,
                code: s.code.toUpperCase()
              },
              replacement: {
                technology: tech.name,
                technologySlug: tech.slug.toLowerCase(),
                regulation: subjectFile.regulation,
                semester: sem.semester,
                groupCode: sem.group?.code?.toUpperCase() ?? null,
                groupLabel: sem.group?.label ?? null,
                code: s.code.toUpperCase(),
                name: s.name,
                credits: s.credit ?? null,
                theoryMaxMarks: s.theoryMaxMarks ?? null,
                practicalMaxMarks: s.practicalMaxMarks ?? null,
                ppwTheory: s.ppwTheory ?? null,
                ppwPractical: s.ppwPractical ?? null,
                type: s.type ?? null
              },
              upsert: true
            }
          });
        }
      }
    }
    for (let i = 0; i < ops.length; i += 500) {
      await BtebSubject.bulkWrite(ops.slice(i, i + 500) as never, { ordered: false });
    }
    summary.subjects += ops.length;
    console.log('Seeded Regulation ' + subjectFile.regulation + ': ' + ops.length + ' subject rows');
  }

  // ---- 3. Home content (create-only, never overwrite) ----
  const home = seed.home ?? { quickAccess: [], studyResources: [], demoNotice: null, demoExam: null, demoCommunityPost: null };
  for (const item of home.quickAccess ?? []) {
    if (await QuickAccessItem.findOne({ slug: item.slug })) continue;
    await QuickAccessItem.create({ ...item, status: 'published', visibility: true });
    summary.quickAccess++;
    console.log('Created QuickAccessItem:', item.slug);
  }
  for (const item of home.studyResources ?? []) {
    if (await StudyResourceCategory.findOne({ slug: item.slug })) continue;
    await StudyResourceCategory.create({ ...item, status: 'published', visibility: true });
    summary.studyResources++;
    console.log('Created StudyResourceCategory:', item.slug);
  }
  if (home.demoNotice && !(await Announcement.findOne({ title: home.demoNotice.title }))) {
    await Announcement.create({
      title: home.demoNotice.title,
      body: home.demoNotice.body,
      category: home.demoNotice.category,
      source: 'admin',
      status: 'published',
      visible: true,
      publishedAt: new Date()
    });
    summary.notices++;
    console.log('Created demo Announcement');
  }
  if (home.demoExam && !(await Exam.findOne({ title: home.demoExam.title }))) {
    await Exam.create({
      title: home.demoExam.title,
      description: home.demoExam.description,
      type: home.demoExam.type,
      durationSec: home.demoExam.durationSec,
      marksPerQuestion: 1,
      status: 'published',
      scheduledAt: new Date(Date.now() + 9 * 24 * 60 * 60 * 1000)
    });
    summary.exams++;
    console.log('Created demo Exam');
  }
  if (admin && home.demoCommunityPost && !(await CommunityPost.findOne({ title: home.demoCommunityPost.title }))) {
    await CommunityPost.create({
      authorId: admin._id,
      title: home.demoCommunityPost.title,
      body: home.demoCommunityPost.body,
      tags: home.demoCommunityPost.tags,
      type: home.demoCommunityPost.type,
      status: 'visible',
      featured: true,
      featuredAt: new Date(),
      featuredBy: admin._id
    });
    summary.posts++;
    console.log('Created demo CommunityPost (featured)');
  }

  // ---- 4. Materials + banners (create-only) ----
  for (const item of seed.materials ?? []) {
    if (await StudyMaterial.findOne({ title: item.title, type: item.type })) continue;
    await StudyMaterial.create({
      type: item.type,
      title: item.title,
      titleBn: item.titleBn,
      description: item.description,
      payload: item.payload ?? {},
      status: item.status ?? 'unpublished',
      downloadAllowed: item.downloadAllowed ?? false,
      previewAllowed: item.previewAllowed ?? true,
      uploadedBy: admin._id
    });
    summary.materials++;
    console.log('Created StudyMaterial:', item.title);
  }
  for (const item of seed.banners ?? []) {
    if (await Banner.findOne({ title: item.title })) continue;
    await Banner.create({
      title: item.title,
      imageUrl: item.imageUrl,
      linkUrl: item.linkUrl ?? '',
      ctaLabel: item.ctaLabel ?? '',
      status: item.status ?? 'draft',
      priority: item.priority ?? 0,
      createdBy: admin._id
    });
    summary.banners++;
    console.log('Created Banner:', item.title);
  }

  // ---- 5. Demo result records + display window (upsert into results_db) ----
  const results = seed.results;
  if (results?.examId && (results.records?.length ?? 0) > 0) {
    const db = mongoose.connection.useDb(env.RESULTS_DB, { useCache: true });
    const now = new Date();
    for (const record of results.records) {
      const doc: Record<string, unknown> = {
        examId: results.examId,
        roll: String(record.roll),
        name: record.name ?? null,
        registrationNo: record.registrationNo || null,
        cgpa: typeof record.cgpa === 'number' ? record.cgpa : null,
        gpa: typeof record.gpa === 'number' ? record.gpa : null,
        examSemester: typeof record.examSemester === 'number' ? record.examSemester : null,
        status: record.status ?? null,
        meta: { title: results.title, demo: true },
        updatedAt: now
      };
      await db.collection('records').replaceOne(
        { examId: results.examId, roll: doc.roll as string },
        doc,
        { upsert: true }
      );
      summary.resultRecords++;
    }
    await db.collection('exams').updateOne(
      { examId: results.examId },
      { $set: { examId: results.examId, title: results.title, recordCount: results.records.length, updatedAt: now } },
      { upsert: true }
    );
    console.log('Upserted ' + results.records.length + ' result record(s) for exam ' + results.examId);
    if (results.activateDisplayWindow) {
      const settings = mongoose.connection.collection('appsettings');
      const current = await settings.findOne({});
      const existing = current?.resultDisplay as { enabled?: boolean } | undefined;
      if (existing?.enabled) {
        console.log('Result display already enabled — settings left untouched.');
      } else {
        await settings.updateOne(
          {},
          {
            $set: {
              'resultDisplay.enabled': true,
              'resultDisplay.examId': results.examId,
              'resultDisplay.startsAt': now,
              'resultDisplay.endsAt': new Date(Date.now() + 30 * 24 * 60 * 60 * 1000)
            }
          },
          { upsert: true }
        );
        console.log('Result display window activated for 30 days (was disabled).');
      }
    }
  }

  console.log('FULL SEED COMPLETE: ' + JSON.stringify(summary));
  return summary;
}

const isDirectRun = process.argv[1] && process.argv[1].replace(/\\/g, '/').endsWith('scripts/seed-all.ts');

if (isDirectRun) {
  const [email, password, name] = process.argv.slice(2);
  runSeedAll({ adminEmail: email, adminPassword: password, adminName: name })
    .then(async () => { await mongoose.disconnect(); process.exit(0); })
    .catch(async (err) => {
      console.error('Seed failed:', err instanceof Error ? err.message : String(err));
      await mongoose.disconnect().catch(() => undefined);
      process.exit(1);
    });
}
