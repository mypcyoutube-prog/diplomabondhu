// Builds the single master seed file data/full-database-seed.json from the
// user's LOCAL data files (which are git-ignored and never touch GitHub):
//
//   data/bteb-subjects-2016.json        (required — subject code/name tables)
//   data/bteb-subjects-2022.json        (required — subject code/name tables)
//   data/full-database-partial.json     (required when no full file exists yet)
//   data/full-database-seed.json        (optional — if present, only the
//                                        subjects section is refreshed so your
//                                        edits to admin/materials/results are
//                                        preserved)
//
//   npx ts-node src/scripts/build-full-seed.ts
import { readFileSync, existsSync, writeFileSync } from 'node:fs';
import path from 'node:path';

interface SubjectFile {
  regulation: number;
  technologies: unknown[];
}

function readJson(file: string): unknown {
  return JSON.parse(readFileSync(file, 'utf-8'));
}

function main() {
  const dataDir = path.resolve(process.cwd(), 'data');

  const s2016Path = path.join(dataDir, 'bteb-subjects-2016.json');
  const s2022Path = path.join(dataDir, 'bteb-subjects-2022.json');
  const partialPath = path.join(dataDir, 'full-database-partial.json');
  const fullPath = path.join(dataDir, 'full-database-seed.json');

  for (const p of [s2016Path, s2022Path]) {
    if (!existsSync(p)) {
      console.error('Missing file: ' + path.relative(process.cwd(), p));
      console.error('Restore it from your local backup (e.g. D:\\diplomabondhu-data-backup) into backend/data/ and run again.');
      process.exit(1);
    }
  }

  const s2016 = readJson(s2016Path) as SubjectFile;
  const s2022 = readJson(s2022Path) as SubjectFile;

  let out: Record<string, unknown>;
  if (existsSync(fullPath)) {
    out = readJson(fullPath) as Record<string, unknown>;
    console.log('full-database-seed.json already exists — refreshing ONLY the subjects section (your other edits are preserved).');
  } else {
    if (!existsSync(partialPath)) {
      console.error('Missing file: backend/data/full-database-partial.json');
      console.error('Copy the partial JSON (downloaded from GitHub Releases) into backend/data/full-database-partial.json and run again.');
      process.exit(1);
    }
    out = readJson(partialPath) as Record<string, unknown>;
    console.log('Building full-database-seed.json from full-database-partial.json + subject files.');
  }

  const rows = (f: SubjectFile): number => {
    let count = 0;
    for (const tech of f.technologies) {
      const t = tech as { semesters: Array<{ subjects: unknown[]; optionalSubjects?: unknown[] }> };
      for (const sem of t.semesters) {
        count += sem.subjects.length + (sem.optionalSubjects?.length ?? 0);
      }
    }
    return count;
  };

  // Key order: admin, subjects, home, materials, banners, results
  const rebuilt: Record<string, unknown> = {};
  rebuilt.admin = out.admin ?? { email: '', password: '', name: 'Main Admin' };
  rebuilt.subjects = { '2016': s2016, '2022': s2022 };
  for (const key of ['home', 'materials', 'banners', 'results']) {
    if (out[key] !== undefined) rebuilt[key] = out[key];
  }

  writeFileSync(fullPath, JSON.stringify(rebuilt, null, 2));
  console.log('Wrote backend/data/full-database-seed.json');
  console.log('  Regulation 2016: ' + rows(s2016) + ' subject rows');
  console.log('  Regulation 2022: ' + rows(s2022) + ' subject rows');
  console.log('Next: npx ts-node src/scripts/seed-all.ts <admin-email> <admin-password> [name]');
}

main();
