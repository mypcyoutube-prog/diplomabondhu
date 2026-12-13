import mongoose, { Schema } from 'mongoose';

export interface IBtebResultSubject {
  code?: string;
  name?: string;
  grade?: string;
  gpa?: number;
}

/**
 * One extracted student result row from one official result sheet.
 *
 * - `{resultFileId, roll}` is unique: a student appears once per sheet, but the
 *   SAME student keeps separate rows across different sheets (history is never
 *   lost, and a revised result creates a new file with its own rows).
 * - Values are only ever stored as extracted from the official PDF — nothing
 *   is invented client-side.
 */
export interface IBtebResultRecord extends mongoose.Document {
  resultFileId: mongoose.Types.ObjectId;
  curriculumSlug?: string;
  examYear?: number;
  semester?: number;
  examSession?: string;
  roll: string;
  registrationNo?: string;
  name?: string;
  fatherName?: string;
  motherName?: string;
  institute?: string;
  technology?: string;
  cgpa?: number;
  gpa?: number;
  /**
   * Cumulative (gpa-map) result sheets print EVERY semester's result on one
   * line per student: `712990 { gpa7: 3.54, gpa6: 3.45, gpa5: ref, ... }`.
   * Stored verbatim — float = real GPA, "ref"/"fail" = the board's own token
   * for that semester. A dedicated per-semester sheet has no such map.
   */
  semesterGpas?: Record<string, number | string | null>;
  /** Highest gpaN key of `semesterGpas` — the sheet's own exam semester. */
  examSemester?: number;
  status?: 'pass' | 'fail' | 'referred' | 'unknown';
  subjects: IBtebResultSubject[];
  sourceUrl?: string;
  createdAt?: Date;
  deletedAt?: Date;
}

const subjectSchema = new Schema<IBtebResultSubject>({
  code: { type: String, maxlength: 50 },
  name: { type: String, maxlength: 300 },
  grade: { type: String, maxlength: 20 },
  gpa: { type: Number }
}, { _id: false });

const schema = new Schema<IBtebResultRecord>({
  resultFileId: { type: Schema.Types.ObjectId, ref: 'BtebResultFile', required: true },
  // No standalone curriculumSlug/examYear indexes: the compound
  // {curriculumSlug, examYear, semester, roll} index below already serves every
  // prefix query, and on Atlas M0 indexSize counts toward the 512 MB quota.
  curriculumSlug: { type: String, trim: true, lowercase: true, maxlength: 100 },
  examYear: { type: Number },
  semester: { type: Number },
  examSession: { type: String, trim: true, maxlength: 100 },
  roll: { type: String, required: true, trim: true, maxlength: 50 },
  registrationNo: { type: String, trim: true, maxlength: 50 },
  name: { type: String, trim: true, maxlength: 300 },
  fatherName: { type: String, trim: true, maxlength: 300 },
  motherName: { type: String, trim: true, maxlength: 300 },
  institute: { type: String, trim: true, maxlength: 300 },
  technology: { type: String, trim: true, maxlength: 300 },
  cgpa: { type: Number, min: 0, max: 4 },
  gpa: { type: Number, min: 0, max: 4 },
  // Values are floats or the official tokens 'ref'/'fail' — kept as Mixed so
  // nothing is coerced away from what the gazette printed.
  semesterGpas: { type: Schema.Types.Mixed },
  examSemester: { type: Number, min: 1, max: 12 },
  status: { type: String, enum: ['pass', 'fail', 'referred', 'unknown'] },
  subjects: { type: [subjectSchema], default: [] },
  sourceUrl: { type: String, maxlength: 1000 },
  // No default: null — writing the field on every row costs ~20 bytes ×
  // millions of rows. Queries filtering deletedAt: null match absent fields too.
  deletedAt: { type: Date }
}, { timestamps: true });

schema.index({ resultFileId: 1, roll: 1 }, { unique: true });
// Roll-only lookups (student search) must not scan millions of rows — the
// compound unique index above starts with resultFileId, so it cannot serve
// a bare { roll } filter.
schema.index({ roll: 1 });
schema.index({ curriculumSlug: 1, examYear: 1, semester: 1, roll: 1 });
schema.index({ registrationNo: 1 });

export const BtebResultRecord = mongoose.model<IBtebResultRecord>('BtebResultRecord', schema);
