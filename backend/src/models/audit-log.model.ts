import mongoose, { Schema } from 'mongoose';

export interface IAuditLog extends mongoose.Document {
  actorId?: mongoose.Types.ObjectId;
  action: string;
  targetType?: string;
  targetId?: mongoose.Types.ObjectId | string;
  before?: unknown;
  after?: unknown;
  ip?: string;
  userAgent?: string;
  at: Date;
}

const auditLogSchema = new Schema<IAuditLog>({
  actorId: { type: Schema.Types.ObjectId, ref: 'User' },
  action: { type: String, required: true, index: true },
  targetType: String,
  targetId: Schema.Types.Mixed,
  before: Schema.Types.Mixed,
  after: Schema.Types.Mixed,
  ip: String,
  userAgent: String,
  at: { type: Date, default: Date.now }
}, { timestamps: false });

// TTL — audit entries self-destruct after 180 days so the log can never fill
// the cluster (Atlas M0 counts indexSize toward the 512 MB quota too).
auditLogSchema.index({ at: 1 }, { expireAfterSeconds: 15552000 });
auditLogSchema.index({ actorId: 1, at: -1 });
auditLogSchema.index({ targetType: 1, targetId: 1 });

export const AuditLog = mongoose.model<IAuditLog>('AuditLog', auditLogSchema);

export interface AuditEntry {
  actorId?: string;
  action: string;
  targetType?: string;
  targetId?: string;
  before?: unknown;
  after?: unknown;
  ip?: string;
  userAgent?: string;
}

export async function writeAudit(entry: AuditEntry): Promise<void> {
  await AuditLog.create({ ...entry, at: new Date() });
}
