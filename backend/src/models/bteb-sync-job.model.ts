import mongoose, { Schema } from 'mongoose';

/** One monitoring run of a BTEB source (live check or scheduled sync). */
export interface IBtebSyncJob extends mongoose.Document {
  sourceId?: mongoose.Types.ObjectId;
  kind: 'notices' | 'results';
  status: 'running' | 'success' | 'failed';
  startedAt: Date;
  finishedAt?: Date;
  itemsFound?: number;
  itemsNew?: number;
  itemsDuplicate?: number;
  error?: string;
  triggeredBy: 'cron' | 'admin' | 'manual';
  logs?: string[];
}

const schema = new Schema<IBtebSyncJob>({
  sourceId: { type: Schema.Types.ObjectId, ref: 'BtebSource' },
  kind: { type: String, enum: ['notices', 'results'], required: true, index: true },
  status: { type: String, enum: ['running', 'success', 'failed'], required: true, index: true },
  startedAt: { type: Date, required: true },
  finishedAt: Date,
  itemsFound: { type: Number, default: 0 },
  itemsNew: { type: Number, default: 0 },
  itemsDuplicate: { type: Number, default: 0 },
  error: { type: String, maxlength: 2000 },
  triggeredBy: { type: String, enum: ['cron', 'admin', 'manual'], default: 'manual' },
  logs: { type: [String], default: [] }
}, { timestamps: true });

schema.index({ startedAt: -1 });

export const BtebSyncJob = mongoose.model<IBtebSyncJob>('BtebSyncJob', schema);
