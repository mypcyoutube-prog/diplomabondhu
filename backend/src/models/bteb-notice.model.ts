import mongoose, { Schema } from 'mongoose';

export const BTEB_NOTICE_CATEGORIES = [
  'result_notice',
  'examination_notice',
  'admission_notice',
  'registration_notice',
  'form_fillup_notice',
  'academic_notice',
  'rescrutiny_notice',
  'other_official_notice'
] as const;

export type BtebNoticeCategory = (typeof BTEB_NOTICE_CATEGORIES)[number];

/**
 * A notice harvested from an official BTEB source. `sourceUrl` is unique so a
 * re-crawl can never create duplicates. The original PDF is kept in GridFS and
 * referenced by `pdfFileId` (never embedded in MongoDB as an inline binary).
 */
export interface IBtebNotice extends mongoose.Document {
  title: string;
  category: BtebNoticeCategory;
  department?: string;
  sourceUrl: string;
  pdfUrl?: string;
  pdfFileId?: mongoose.Types.ObjectId;
  pdfSha256?: string;
  publishedAt?: Date;
  sourceId?: mongoose.Types.ObjectId;
  status: 'pending' | 'published' | 'rejected';
  publishedToAppAt?: Date;
  notifiedAt?: Date;
  createdBy?: mongoose.Types.ObjectId;
  deletedAt?: Date;
}

const schema = new Schema<IBtebNotice>({
  title: { type: String, required: true, trim: true, maxlength: 500 },
  category: { type: String, enum: [...BTEB_NOTICE_CATEGORIES], required: true, index: true },
  department: { type: String, trim: true, maxlength: 200 },
  sourceUrl: { type: String, required: true, unique: true, trim: true, maxlength: 1000 },
  pdfUrl: { type: String, trim: true, maxlength: 1000 },
  pdfFileId: { type: Schema.Types.ObjectId },
  pdfSha256: { type: String, maxlength: 64 },
  publishedAt: Date,
  sourceId: { type: Schema.Types.ObjectId, ref: 'BtebSource' },
  status: { type: String, enum: ['pending', 'published', 'rejected'], default: 'pending', index: true },
  publishedToAppAt: Date,
  notifiedAt: Date,
  createdBy: { type: Schema.Types.ObjectId, ref: 'User' },
  deletedAt: { type: Date, default: null }
}, { timestamps: true, optimisticConcurrency: true });

schema.index({ publishedAt: -1 });

export const BtebNotice = mongoose.model<IBtebNotice>('BtebNotice', schema);
