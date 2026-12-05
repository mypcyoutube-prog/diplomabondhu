// Idempotent materials/banners seed. Reads backend/data/materials-seed.json
// (same data-file pattern as seed-home-defaults.ts) and creates items only
// when their title (+type for materials) does not exist at all. Never updates
// or overwrites existing content — add real Drive/direct links in the JSON,
// run it, then publish from the Admin Panel.
//
//   npx ts-node src/scripts/seed-materials.ts
// Safe to run repeatedly.
import fs from 'node:fs';
import path from 'node:path';
import mongoose from 'mongoose';
import { loadEnv } from '../config/env';
import { StudyMaterial } from '../models/study-material.model';
import { Banner } from '../models/banner.model';
import { User } from '../models/user.model';

interface SeedMaterial {
  type: 'book' | 'note' | 'video' | 'past_question' | 'subject_material';
  title: string;
  titleBn?: string;
  description?: string;
  payload: {
    fileUrl?: string;
    externalUrl?: string;
    examYear?: number;
    sizeBytes?: number;
    pageCount?: number;
    thumbnailUrl?: string;
    author?: string;
    edition?: string;
    durationSec?: number;
  };
  status: 'draft' | 'published' | 'unpublished';
  downloadAllowed?: boolean;
  previewAllowed?: boolean;
  displayOrder?: number;
}

interface SeedBanner {
  title: string;
  imageUrl: string;
  linkUrl?: string;
  ctaLabel?: string;
  status: 'draft' | 'published';
  priority?: number;
}

interface MaterialsSeedFile {
  materials: SeedMaterial[];
  banners: SeedBanner[];
}

function loadMaterialsSeed(): MaterialsSeedFile {
  const file = path.resolve(process.cwd(), 'data', 'materials-seed.json');
  return JSON.parse(fs.readFileSync(file, 'utf-8')) as MaterialsSeedFile;
}

async function seedMaterials() {
  const env = loadEnv();
  const seed = loadMaterialsSeed();
  await mongoose.connect(env.MONGODB_URI);
  console.log('Environment check: MONGODB_URI host =', new URL(env.MONGODB_URI.replace('mongodb://', 'http://')).host);

  const admin = await User.findOne({ role: 'admin', status: 'active' });
  if (!admin) {
    console.log('No active admin user found — run seed-admin.ts first. Aborting without changes.');
    await mongoose.disconnect();
    process.exit(1);
  }

  let created = 0;
  let existing = 0;

  for (const item of seed.materials) {
    const exists = await StudyMaterial.findOne({ title: item.title, type: item.type });
    if (exists) { existing++; continue; }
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
    created++;
    console.log('Created StudyMaterial:', item.title);
  }

  for (const item of seed.banners) {
    const exists = await Banner.findOne({ title: item.title });
    if (exists) { existing++; continue; }
    await Banner.create({
      title: item.title,
      imageUrl: item.imageUrl,
      linkUrl: item.linkUrl ?? '',
      ctaLabel: item.ctaLabel ?? '',
      status: item.status ?? 'draft',
      priority: item.priority ?? 0,
      createdBy: admin._id
    });
    created++;
    console.log('Created Banner:', item.title);
  }

  console.log('Seed complete: ' + created + ' created, ' + existing + ' already existed (skipped).');
  console.log('Next: replace REPLACE_ME entries with real links in data/materials-seed.json, or upload PDFs from Admin Panel, then Publish.');
  await mongoose.disconnect();
}

seedMaterials().catch((err) => {
  console.error('Seed failed:', err instanceof Error ? err.message : String(err));
  process.exit(1);
});
