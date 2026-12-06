import mongoose, { Schema } from 'mongoose';

export const BTEB_RESULT_TYPES = ['regular', 'rescrutiny', 'revised', 'other'] as const;
export type BtebResultType = (typeof BTEB_RESULT_TYPES)[number];

/**
 * Metadata for one official BTEB result PDF. `sha256` and `sourceUrl` are
 * unique — the same PDF is never downloaded or processed twice. `pdfFileId`
 * references the original file in GridFS.
 */
export interface IBtebResultFile extends mongoose.Document {
  sourceUrl: string;
  sha256: string;
  pdfFileId?: mongoose.Types.ObjectId;
  fileName?: string;
  sizeBytes?: number;
  curriculumSlug?: string;
  examYear?: number;
  semester?: number;
  examSession?: string;
  resultType: BtebResultType;
  status: 'pending' | 'processing' | 'processed' | 'failed' | 'review';
  recordCount?: number;
  warnings?: string[];
  importedJobId?: mongoose.Types.ObjectId;
  createdBy?: mongoose.Types.ObjectId;
  deletedAt?: Date;
}

const schema = new Schema<IBtebResultFile>({
  sourceUrl: { type: String, required: true, unique: true, trim: true, maxlength: 1000 },
  sha256: { type: String, required: true, unique: true, maxlength: 64 },
  pdfFileId: { type: Schema.Types.ObjectId },
  fileName: { type: String, trim: true, maxlength: 300 },
  sizeBytes: { type: Number },
  curriculumSlug: { type: String, trim: true, lowercase: true, maxlength: 100, index: true },
  examYear: { type: Number, index: true },
  semester: { type: Number },
  examSession: { type: String, trim: true, maxlength: 100 },
  resultType: { type: String, enum: [...BTEB_RESULT_TYPES], default: 'regular', index: true },
  status: { type: String, enum: ['pending', 'processing', 'processed', 'failed', 'review'], default: 'pending', index: true },
  recordCount: { type: Number },
  warnings: { type: [String], default: [] },
  importedJobId: { type: Schema.Types.ObjectId, ref: 'BtebImportJob' },
  createdBy: { type: Schema.Types.ObjectId, ref: 'User' },
  deletedAt: { type: Date, default: null }
}, { timestamps: true, optimisticConcurrency: true });

schema.index({ curriculumSlug: 1, examYear: 1, semester: 1 });

export const BtebResultFile = mongoose.model<IBtebResultFile>('BtebResultFile', schema);
