import mongoose, { Schema } from 'mongoose';

/**
 * Official BTEB source configuration. URLs are intentionally configurable
 * (NOT hardcoded) so the admin can repoint the automation when BTEB changes
 * its website layout or domain.
 */
export interface IBtebSource extends mongoose.Document {
  name: string;
  kind: 'notices' | 'results';
  baseUrl: string;
  listUrls: string[];
  enabled: boolean;
  checkIntervalMinutes: number;
  lastCheckedAt?: Date;
  lastSuccessAt?: Date;
  monitoringStatus: 'active' | 'paused' | 'error';
  lastError?: string;
  createdBy?: mongoose.Types.ObjectId;
  deletedAt?: Date;
}

const schema = new Schema<IBtebSource>({
  name: { type: String, required: true, trim: true, maxlength: 200 },
  kind: { type: String, enum: ['notices', 'results'], required: true, index: true },
  baseUrl: { type: String, required: true, trim: true, maxlength: 500 },
  listUrls: { type: [String], default: [] },
  enabled: { type: Boolean, default: true },
  checkIntervalMinutes: { type: Number, default: 180, min: 15, max: 10080 },
  lastCheckedAt: Date,
  lastSuccessAt: Date,
  monitoringStatus: { type: String, enum: ['active', 'paused', 'error'], default: 'active', index: true },
  lastError: { type: String, maxlength: 2000 },
  createdBy: { type: Schema.Types.ObjectId, ref: 'User' },
  deletedAt: { type: Date, default: null }
}, { timestamps: true, optimisticConcurrency: true });

schema.index({ kind: 1, name: 1 });

export const BtebSource = mongoose.model<IBtebSource>('BtebSource', schema);
