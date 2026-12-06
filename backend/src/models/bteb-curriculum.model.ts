import mongoose, { Schema } from 'mongoose';

/**
 * Curriculum configuration (Diploma in Engineering, Textile, Agriculture, ...).
 * Result monitoring is per-curriculum so one curriculum publishing late never
 * blocks another.
 */
export interface IBtebCurriculum extends mongoose.Document {
  slug: string;
  name: string;
  examinationType: string;
  resultCategory?: string;
  semesters: number[];
  enabled: boolean;
  lastCheckedAt?: Date;
  lastSuccessSyncAt?: Date;
  monitoringStatus: 'active' | 'paused' | 'error';
  lastError?: string;
  createdBy?: mongoose.Types.ObjectId;
  deletedAt?: Date;
}

const schema = new Schema<IBtebCurriculum>({
  slug: { type: String, required: true, unique: true, trim: true, lowercase: true, maxlength: 100 },
  name: { type: String, required: true, trim: true, maxlength: 200 },
  examinationType: { type: String, trim: true, maxlength: 200 },
  resultCategory: { type: String, trim: true, maxlength: 200 },
  semesters: { type: [Number], default: [] },
  enabled: { type: Boolean, default: true, index: true },
  lastCheckedAt: Date,
  lastSuccessSyncAt: Date,
  monitoringStatus: { type: String, enum: ['active', 'paused', 'error'], default: 'active' },
  lastError: { type: String, maxlength: 2000 },
  createdBy: { type: Schema.Types.ObjectId, ref: 'User' },
  deletedAt: { type: Date, default: null }
}, { timestamps: true, optimisticConcurrency: true });

export const BtebCurriculum = mongoose.model<IBtebCurriculum>('BtebCurriculum', schema);
