import { Router, type Request } from 'express';
import { Types } from 'mongoose';
import type { Env } from '../../config/env';
import { requireServiceToken } from '../../middlewares/service-token';
import { validate } from '../../middlewares/validate';
import { ok } from '../../core/response';
import { writeAudit } from '../../models/audit-log.model';
import * as svc from './bteb.service';
import {
  bulkRecordsIngestSchema, idParam, importJobProgressSchema, noticeIngestSchema,
  processingErrorIngestSchema, resultFileIngestSchema, resultFileStatusSchema,
  syncJobIngestSchema
} from './bteb.schemas';

/**
 * Machine-to-machine ingest endpoints for the Python BTEB automation service.
 * Mounted at /api/v1/bteb/ingest and protected by the shared
 * RESULT_SERVICE_TOKEN (NOT JWT) — the Python service has no user account.
 *
 * All writes stay idempotent (duplicate notices/files are reported, never
 * re-created; records upsert per {resultFileId, roll}).
 */
export function btebIngestRoutes(env: Env) {
  const router = Router();
  router.use(requireServiceToken(env.RESULT_SERVICE_TOKEN));

  // Reserved system actor for audit entries made by the Python automation
  // service (it has no user account; the audit model requires an ObjectId).
  const SYSTEM_ACTOR_ID = new Types.ObjectId('000000000000000000000001');

  router.post('/notice', validate({ body: noticeIngestSchema }), async (req, res, next) => {
    try {
      const body = req.body as Record<string, unknown>;
      const { action, notice } = await svc.ingestNotice(body);
      if (action === 'created') {
        await writeAudit({
          action: 'bteb.notice.ingested',
          targetType: 'BtebNotice',
          targetId: String(notice._id),
          actorId: SYSTEM_ACTOR_ID.toString(),
          after: { title: notice.title, category: notice.category, sourceUrl: notice.sourceUrl }
        });
      }
      return ok(res, { action, noticeId: String(notice._id) }, action === 'created' ? 201 : 200);
    } catch (err) { next(err); }
  });

  router.post('/result-file', validate({ body: resultFileIngestSchema }), async (req, res, next) => {
    try {
      const body = req.body as Record<string, unknown>;
      const { action, file } = await svc.ingestResultFile(body);
      if (action === 'created') {
        await writeAudit({
          action: 'bteb.result_file.ingested',
          targetType: 'BtebResultFile',
          targetId: String(file._id),
          actorId: SYSTEM_ACTOR_ID.toString(),
          after: { sourceUrl: file.sourceUrl, sha256: file.sha256 }
        });
      }
      return ok(res, { action, resultFileId: String(file._id) }, action === 'created' ? 201 : 200);
    } catch (err) { next(err); }
  });

  // Parse lifecycle reported by the Python importer: processing → processed | failed | review.
  router.post('/result-file/:id/status', validate({ params: idParam, body: resultFileStatusSchema }), async (req, res, next) => {
    try {
      const body = req.body as { status: 'processing' | 'processed' | 'failed' | 'review'; recordCount?: number; error?: string };
      const file = await svc.updateResultFileStatus((req as Request & { validatedParams?: { id: string } }).validatedParams!.id, body);
      await writeAudit({
        action: 'bteb.result_file.status_updated',
        targetType: 'BtebResultFile',
        targetId: String(file._id),
        actorId: SYSTEM_ACTOR_ID.toString(),
        after: { status: file.status, recordCount: file.recordCount ?? null, error: body.error ?? null }
      });
      return ok(res, { resultFileId: String(file._id), status: file.status });
    } catch (err) { next(err); }
  });

  router.post('/records', validate({ body: bulkRecordsIngestSchema }), async (req, res, next) => {
    try {
      const body = req.body as { records: Parameters<typeof svc.ingestRecords>[0] };
      const result = await svc.ingestRecords(body.records);
      return ok(res, result, 201);
    } catch (err) { next(err); }
  });

  router.post('/sync-job', validate({ body: syncJobIngestSchema }), async (req, res, next) => {
    try {
      const body = req.body as Record<string, unknown>;
      const job = await svc.createSyncJob(body);
      return ok(res, { syncJobId: String(job._id) }, 201);
    } catch (err) { next(err); }
  });

  // Historical import engine lifecycle: the Python importer reports progress,
  // cursor position (resume point) and honest status transitions.
  router.post('/import-job/:id/progress', validate({ params: idParam, body: importJobProgressSchema }), async (req, res, next) => {
    try {
      const body = req.body as Record<string, unknown>;
      const job = await svc.updateImportJobProgress((req as Request & { validatedParams?: { id: string } }).validatedParams!.id, body);
      return ok(res, {
        importJobId: String(job._id), status: job.status,
        processedItems: job.processedItems, totalItems: job.totalItems
      });
    } catch (err) { next(err); }
  });

  router.post('/processing-error', validate({ body: processingErrorIngestSchema }), async (req, res, next) => {
    try {
      const body = req.body as Record<string, unknown>;
      const error = await svc.createProcessingError(body as Parameters<typeof svc.createProcessingError>[0]);
      return ok(res, { processingErrorId: String(error._id) }, 201);
    } catch (err) { next(err); }
  });

  return router;
}
