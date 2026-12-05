# Seed data — LOCAL ONLY, never committed to GitHub

This folder holds YOUR database seed files. They are git-ignored
(`data/*.json` in `backend/.gitignore`) so your real content — subject data,
Drive links, result records — never leaves your PC.

## Expected files

| File | Used by | What it holds |
|---|---|---|
| `full-database-seed.json` | `src/scripts/seed-all.ts` | EVERYTHING in one file: BTEB subjects (2016+2022), home content, materials, banners, demo results, optional admin |
| `bteb-subjects-2016.json` / `bteb-subjects-2022.json` | `src/scripts/seed-bteb-subjects.ts` | Subject code/name/credit tables per technology+semester |
| `home-seed.json` | `src/scripts/seed-home-defaults.ts` | Quick access tiles, study resources, demo notice/exam/post |
| `materials-seed.json` | `src/scripts/seed-materials.ts` | Books/notes/questions/videos + banners |
| `results-seed.json` | `src/scripts/seed-demo-result.ts` | Demo result records + display window |

## How to use

1. Put your JSON file(s) here (e.g. `full-database-seed.json`).
2. Run the matching script, e.g.
   `npx ts-node src/scripts/seed-all.ts <admin-email> <admin-password> [name]`
3. Scripts are idempotent and never overwrite existing database documents.

If a file is missing the script exits with a clear "ENOENT … full-database-seed.json"
error — that means the JSON is not in this folder.

Keep your own backup of these files (e.g. `D:\diplomabondhu-data-backup`).
The app itself NEVER reads these files at runtime — only the seed scripts do;
the running application reads exclusively from MongoDB.
