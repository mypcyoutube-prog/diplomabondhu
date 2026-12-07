import mongoose, { Schema } from 'mongoose';

/**
 * Historical import job (old notices / old result PDFs). Supports
 * start / pause / resume / retry via `status` + `cursor`, and reports honest
 * progress — never a fake completion.
 */
export interface IBtebImportJob extends mongoose.Document {
  kind: 'notices' | 'results';
  status: 'queued' | 'running' | 'paused' | 'completed' | 'failed';
  totalItems?: number;
  processedItems?: number;
  newItems?: number;
  duplicateItems?: number;
  failedItems?: number;
  cursor?: string | null;
  filters: {
    curriculumSlug?: string;
    examYear?: number;
    semester?: number;
    sourceId?: mongoose.Types.ObjectId;
    reparse?: boolean;
    deepScan?: boolean;
    // Official results-page mode: walk bteb.gov.bd's "ফলাফল" page (Drive
    // folders + direct PDFs, 2019–2026 gazettes) instead of notice PDFs.
    resultsPage?: boolean;
    // Quota guard: only import gazettes from this exam year onwards.
    minYear?: number;
  };
  startedAt?: Date | null;
  finishedAt?: Date | null;
  error?: string | null;
  // 'cron' = queued automatically by the Python notice scheduler.
  triggeredBy: 'admin' | 'manual' | 'cron';
  createdBy?: mongoose.Types.ObjectId;
}

const schema = new Schema<IBtebImportJob>({
  kind: { type: String, enum: ['notices', 'results'], required: true, index: true },
  status: { type: String, enum: ['queued', 'running', 'paused', 'completed', 'failed'], required: true, index: true },
  totalItems: { type: Number, default: 0 },
  processedItems: { type: Number, default: 0 },
  newItems: { type: Number, default: 0 },
  duplicateItems: { type: Number, default: 0 },
  failedItems: { type: Number, default: 0 },
  cursor: { type: String, maxlength: 1000 },
  filters: {
    curriculumSlug: { type: String, trim: true, lowercase: true, maxlength: 100 },
    examYear: { type: Number },
    semester: { type: Number },
    sourceId: { type: Schema.Types.ObjectId, ref: 'BtebSource' },
    reparse: { type: Boolean, default: false },
    // Probe every notice PDF for gazette content (any category), not just
    // result_notice items — real gazettes often attach to other notices.
    deepScan: { type: Boolean, default: false },
    // Walk the official results page (2019–2026 gazettes on Drive/direct PDFs).
    resultsPage: { type: Boolean, default: false },
    // Quota guard: only import gazettes from this exam year onwards.
    minYear: { type: Number }
  },
  startedAt: Date,
  finishedAt: Date,
  error: { type: String, maxlength: 2000 },
  // 'cron' MUST be accepted here: the automatic scheduler inserts cron jobs
  // directly, and every progress update re-saves the doc — a missing enum
  // value made Mongoose reject each progress push with a 400.
  triggeredBy: { type: String, enum: ['admin', 'manual', 'cron'], default: 'admin' },
  createdBy: { type: Schema.Types.ObjectId, ref: 'User' }
}, { timestamps: true, optimisticConcurrency: true });

export const BtebImportJob = mongoose.model<IBtebImportJob>('BtebImportJob', schema);
