/**
 * Seed the default BTEB automation configuration into MongoDB:
 *   - notice source(s) pointing at the official bteb.gov.bd notice listing
 *   - 7 curriculum configurations (Engineering, Textile, Agriculture,
 *     Fisheries, Forestry, Livestock, Tourism & Hospitality)
 *
 * Idempotent (never overwrites an existing source/curriculum). This script
 * only INSERTS initial configuration; the admin edits everything afterwards
 * from the Admin Panel (BTEB Management) — per project rule, runtime data
 * lives in the database, never in code.
 *
 * Usage (from backend/):
 *   npx ts-node src/scripts/seed-bteb-config.ts <adminEmail> <adminPassword> [adminName]
 */

import mongoose from 'mongoose';
import { loadEnv } from '../config/env';
import { BtebSource } from '../models/bteb-source.model';
import { BtebCurriculum } from '../models/bteb-curriculum.model';
import { User } from '../models/user.model';

const BASE = 'https://bteb.gov.bd';

const NOTICE_SOURCES = [
  {
    name: 'BTEB Official Notices (bteb.gov.bd)',
    kind: 'notices' as const,
    baseUrl: BASE,
    listUrls: [`${BASE}/site/view/notices`],
    checkIntervalMinutes: 60
  }
];

const CURRICULUMS = [
  { slug: 'diploma-in-engineering', name: 'Diploma in Engineering', examinationType: 'semester', resultCategory: 'diploma_engineering', semesters: [1, 2, 3, 4, 5, 6, 7, 8] },
  { slug: 'diploma-in-textile-engineering', name: 'Diploma in Textile Engineering', examinationType: 'semester', resultCategory: 'diploma_textile', semesters: [1, 2, 3, 4, 5, 6, 7, 8] },
  { slug: 'diploma-in-agriculture', name: 'Diploma in Agriculture', examinationType: 'semester', resultCategory: 'diploma_agriculture', semesters: [1, 2, 3, 4, 5, 6] },
  { slug: 'diploma-in-fisheries', name: 'Diploma in Fisheries', examinationType: 'semester', resultCategory: 'diploma_fisheries', semesters: [1, 2, 3, 4, 5, 6] },
  { slug: 'diploma-in-forestry', name: 'Diploma in Forestry', examinationType: 'semester', resultCategory: 'diploma_forestry', semesters: [1, 2, 3, 4, 5, 6] },
  { slug: 'diploma-in-livestock', name: 'Diploma in Livestock', examinationType: 'semester', resultCategory: 'diploma_livestock', semesters: [1, 2, 3, 4, 5, 6] },
  { slug: 'diploma-in-tourism-hospitality', name: 'Diploma in Tourism & Hospitality', examinationType: 'semester', resultCategory: 'diploma_tourism_hospitality', semesters: [1, 2, 3, 4, 5, 6] }
];

async function main() {
  const [email, password, nameArg] = process.argv.slice(2);
  if (!email || !password) {
    console.error('Usage: npx ts-node src/scripts/seed-bteb-config.ts <adminEmail> <adminPassword> [adminName]');
    process.exit(1);
  }
  const env = loadEnv();
  await mongoose.connect(env.MONGODB_URI);
  console.log(`Environment check: MONGODB_URI host = ${new URL(env.MONGODB_URI).host}`);

  let createdBy = (await User.findOne({ role: 'admin', status: 'active' }))?._id;
  if (!createdBy) {
    const bcrypt = (await import('bcryptjs')).default;
    const admin = await User.create({
      name: nameArg || 'Main Admin', email, passwordHash: await bcrypt.hash(password, 10), role: 'admin'
    });
    createdBy = admin._id;
    console.log(`Created admin account: ${email}`);
  }

  let sources = 0;
  for (const source of NOTICE_SOURCES) {
    const exists = await BtebSource.findOne({ name: source.name, deletedAt: null });
    if (exists) continue;
    await BtebSource.create({ ...source, createdBy });
    console.log(`Created BtebSource: ${source.name}`);
    sources += 1;
  }

  let curriculums = 0;
  for (const curriculum of CURRICULUMS) {
    const exists = await BtebCurriculum.findOne({ slug: curriculum.slug });
    if (exists) continue;
    await BtebCurriculum.create({ ...curriculum, createdBy });
    console.log(`Created BtebCurriculum: ${curriculum.slug}`);
    curriculums += 1;
  }

  console.log(`BTEB CONFIG SEED COMPLETE: {"sources":${sources},"curriculums":${curriculums}}`);
  await mongoose.disconnect();
}

main().catch((err) => { console.error(err); process.exit(1); });
