// GridFS must come from the SAME mongodb driver copy that mongoose uses for
// its live connection (mongoose bundles mongodb@6.20 while mongodb-memory-server
// hoists 6.22) — mixing driver instances breaks runtime serialization.
import { GridFSBucket, ObjectId } from 'mongoose/node_modules/mongodb';
import mongoose from 'mongoose';
import { validationError } from './errors';

export const PDF_MAX_BYTES = 25 * 1024 * 1024;
const PDF_MAGIC = Buffer.from('%PDF-');

export interface UploadedPdf {
  fileId: string;
  fileUrl: string;
  fileName: string;
  sizeBytes: number;
}

export function validatePdfBuffer(buf: unknown): asserts buf is Buffer {
  if (!Buffer.isBuffer(buf) || buf.length === 0) {
    throw validationError('PDF file body is empty');
  }
  if (buf.length > PDF_MAX_BYTES) {
    throw validationError('PDF file exceeds the 25 MB limit');
  }
  if (buf.length < 5 || !buf.subarray(0, 5).equals(PDF_MAGIC)) {
    throw validationError('File is not a valid PDF (missing %PDF- header)');
  }
}

function pdfBucket(): GridFSBucket {
  if (!mongoose.connection.db) throw validationError('Database is not connected');
  return new GridFSBucket(mongoose.connection.db, { bucketName: 'pdfs' });
}

function sanitizeFileName(raw: string): string {
  const name = raw.replace(/[^\w.\-() ]+/g, '_').replace(/\s+/g, ' ').trim().slice(0, 200);
  return name || 'document.pdf';
}

export async function uploadPdf(
  buffer: Buffer,
  rawFileName: string,
  metadata: Record<string, unknown> = {}
): Promise<UploadedPdf> {
  validatePdfBuffer(buffer);
  const bucket = pdfBucket();
  const fileName = sanitizeFileName(rawFileName);
  const uploadStream = bucket.openUploadStream(fileName, { metadata });
  await new Promise<void>((resolve, reject) => {
    uploadStream.once('finish', () => resolve());
    uploadStream.once('error', (err) => reject(err));
    uploadStream.end(buffer);
  });
  const fileId = String(uploadStream.id as ObjectId);
  // Relative to the mobile client's API base (…/api/v1): dio concatenates
  // baseUrl + path, so the leading /api/v1 prefix must NOT be included.
  return {
    fileId,
    fileUrl: `/materials/files/${fileId}`,
    fileName,
    sizeBytes: buffer.length
  };
}

export interface PdfDownload {
  stream: NodeJS.ReadableStream;
  length: number;
  fileName: string;
}

export async function openPdfDownload(fileId: string): Promise<PdfDownload | null> {
  if (!/^[0-9a-fA-F]{24}$/.test(fileId)) return null;
  const bucket = pdfBucket();
  const oid = new ObjectId(fileId);
  const files = await bucket.find({ _id: oid }).limit(1).toArray();
  const info = files[0];
  if (!info) return null;
  return {
    stream: bucket.openDownloadStream(oid),
    length: Number(info.length ?? 0),
    fileName: typeof info.filename === 'string' && info.filename ? info.filename : 'document.pdf'
  };
}
