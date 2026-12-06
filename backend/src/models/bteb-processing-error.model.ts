import mongoose, { Schema } from 'mongoose';

/** Processing failure log (download, parse, validation, OCR, import stages). */
export interface IBtebProcessingError extends mongoose.Document {
  stage: 'download' | 'parse' | 'validation' | 'ocr' | 'import' | 'other';
  message: string;
  resultFileId?: mongoose.Types.ObjectId;
  noticeId?: mongoose.Types.ObjectId;
  importJobId?: mongoose.Types.ObjectId;
  payloadSnippet?: string;
  resolved: boolean;
  resolvedAt?: Date;
  resolvedBy?: mongoose.Types.ObjectId;
}

const schema = new Schema<IBtebProcessingError>({
  stage: { type: String, enum: ['download', 'parse', 'validation', 'ocr', 'import', 'other'], required: true, index: true },
  message: { type: String, required: true, maxlength: 2000 },
  resultFileId: { type: Schema.Types.ObjectId, ref: 'BtebResultFile' },
  noticeId: { type: Schema.Types.ObjectId, ref: 'BtebNotice' },
  importJobId: { type: Schema.Types.ObjectId, ref: 'BtebImportJob' },
  payloadSnippet: { type: String, maxlength: 4000 },
  resolved: { type: Boolean, default: false, index: true },
  resolvedAt: Date,
  resolvedBy: { type: Schema.Types.ObjectId, ref: 'User' }
}, { timestamps: true });

schema.index({ createdAt: -1 });

export const BtebProcessingError = mongoose.model<IBtebProcessingError>('BtebProcessingError', schema);
