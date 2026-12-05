import { z } from 'zod';

export const checkQuerySchema = z.object({
  examId: z.string().min(1).max(120).regex(/^[A-Za-z0-9._-]+$/, 'Invalid exam id'),
  roll: z.string().regex(/^\d{6,10}$/, 'Roll must be 6-10 digits'),
  registrationNo: z.string().regex(/^\d{6,15}$/, 'Registration must be 6-15 digits').optional()
});

export type CheckQuery = z.infer<typeof checkQuerySchema>;

export const historyQuerySchema = z.object({
  roll: z.string().regex(/^\d{6,10}$/, 'Roll must be 6-10 digits'),
  registrationNo: z.string().regex(/^\d{6,15}$/, 'Registration must be 6-15 digits').optional()
});

export type HistoryQuery = z.infer<typeof historyQuerySchema>;

export const jobIdParamSchema = z.object({
  jobId: z.string().regex(/^[a-f0-9]{24}$/, 'Invalid job id')
});

export type JobIdParam = z.infer<typeof jobIdParamSchema>;

export const parseUrlBodySchema = z.object({
  url: z.string().url('Invalid URL').max(2000).refine(
    (value) => value.startsWith('http://') || value.startsWith('https://'),
    'Only http(s) URLs are allowed'
  ),
  examId: z.string().max(120).regex(/^[A-Za-z0-9._-]*$/, 'Invalid exam id').optional(),
  title: z.string().max(200).optional()
});

export type ParseUrlBody = z.infer<typeof parseUrlBodySchema>;

export const driveKeyBodySchema = z
  .object({
    apiKey: z.string().trim().max(200).nullable().optional()
  })
  .strip();

export type DriveKeyBody = z.infer<typeof driveKeyBodySchema>;

export const driveFolderBodySchema = z
  .object({
    folderUrl: z.string().trim().min(10).max(2000)
  })
  .strip();

export type DriveFolderBody = z.infer<typeof driveFolderBodySchema>;

export const importBodySchema = z.object({
  batchId: z.string().regex(/^[a-f0-9]{24}$/, 'Invalid batch id'),
  examId: z.string().min(1).max(120).regex(/^[A-Za-z0-9._-]+$/, 'Invalid exam id'),
  title: z.string().min(1).max(200).optional()
});

export type ImportBody = z.infer<typeof importBodySchema>;

export const recordIdParamSchema = z.object({
  id: z.string().regex(/^[a-f0-9]{24}$/, 'Invalid record id')
});

export type RecordIdParam = z.infer<typeof recordIdParamSchema>;

export const adminRecordsQuerySchema = z.object({
  examId: z.string().trim().min(1).max(120).optional(),
  roll: z.string().trim().min(1).max(60).optional(),
  page: z.coerce.number().int().min(1).default(1),
  limit: z.coerce.number().int().min(1).max(100).default(20)
});

export type AdminRecordsQuery = z.infer<typeof adminRecordsQuerySchema>;

export const adminRecordUpdateSchema = z.object({
  name: z.string().trim().max(200).nullable().optional(),
  registrationNo: z.string().trim().max(60).nullable().optional(),
  cgpa: z.number().min(0).max(4).nullable().optional(),
  gpa: z.number().min(0).max(4).nullable().optional(),
  status: z.string().trim().max(40).nullable().optional(),
  examSemester: z.number().int().min(1).max(12).nullable().optional()
});

export type AdminRecordUpdate = z.infer<typeof adminRecordUpdateSchema>;
