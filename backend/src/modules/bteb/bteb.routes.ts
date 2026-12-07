import { Router } from 'express';
import { z } from 'zod';
import type { Env } from '../../config/env';
import { requireAuth } from '../../middlewares/auth';
import { requirePermission } from '../../middlewares/rbac';
import { validate } from '../../middlewares/validate';
import { ok } from '../../core/response';
import { PERMISSIONS } from '../../core/permissions';
import { writeAudit } from '../../models/audit-log.model';
import * as svc from './bteb.service';
import {
  btebSearchQuerySchema, curriculumBodySchema, curriculumUpdateSchema, idParam, importJobBodySchema, importJobStatusSchema,
  noticeListQuerySchema, noticeStatusBodySchema, recordListQuerySchema, resultListQuerySchema, sourceBodySchema, sourceUpdateSchema
} from './bteb.schemas';

type Validated<T> = { validatedQuery?: T; validatedParams?: T };

export function btebAdminRoutes(env: Env) {
  const router = Router();
  router.use(requireAuth(env.JWT_ACCESS_SECRET), requirePermission(PERMISSIONS.CONTENT_MANAGE));

  /* ---- Sources ---- */
  router.get('/sources', validate({ query: z.object({ page: z.coerce.number().int().min(1).default(1), limit: z.coerce.number().int().min(1).max(100).default(20) }) }), async (req, res, next) => {
    try {
      const q = (req as unknown as Validated<{ page: number; limit: number }>).validatedQuery!;
      const { items, meta } = await svc.listSources(q.page, q.limit);
      return ok(res, { items }, 200, meta);
    } catch (err) { next(err); }
  });

  router.post('/sources', validate({ body: sourceBodySchema }), async (req, res, next) => {
    try {
      const body = req.body as Record<string, unknown>;
      const source = await svc.createSource(body, req.auth!.id);
      await writeAudit({ action: 'bteb.source.created', targetType: 'BtebSource', targetId: String(source._id), actorId: req.auth!.id, after: { name: source.name, kind: source.kind } });
      return ok(res, { source }, 201);
    } catch (err) { next(err); }
  });

  router.patch('/sources/:id', validate({ params: idParam, body: sourceUpdateSchema }), async (req, res, next) => {
    try {
      const params = (req as unknown as Validated<{ id: string }>).validatedParams!;
      const body = req.body as Record<string, unknown>;
      const source = await svc.updateSource(params.id, body);
      await writeAudit({ action: 'bteb.source.updated', targetType: 'BtebSource', targetId: params.id, actorId: req.auth!.id });
      return ok(res, { source });
    } catch (err) { next(err); }
  });

  router.delete('/sources/:id', validate({ params: idParam }), async (req, res, next) => {
    try {
      const params = (req as unknown as Validated<{ id: string }>).validatedParams!;
      await svc.deleteSource(params.id);
      await writeAudit({ action: 'bteb.source.deleted', targetType: 'BtebSource', targetId: params.id, actorId: req.auth!.id });
      return ok(res, { deleted: true });
    } catch (err) { next(err); }
  });

  /* ---- Curriculums ---- */
  router.get('/curriculums', async (_req, res, next) => {
    try {
      const { items, meta } = await svc.listCurriculums(1, 100);
      return ok(res, { items }, 200, meta);
    } catch (err) { next(err); }
  });

  router.post('/curriculums', validate({ body: curriculumBodySchema }), async (req, res, next) => {
    try {
      const body = req.body as Record<string, unknown>;
      const curriculum = await svc.createCurriculum(body, req.auth!.id);
      await writeAudit({ action: 'bteb.curriculum.created', targetType: 'BtebCurriculum', targetId: String(curriculum._id), actorId: req.auth!.id, after: { slug: curriculum.slug } });
      return ok(res, { curriculum }, 201);
    } catch (err) { next(err); }
  });

  router.patch('/curriculums/:id', validate({ params: idParam, body: curriculumUpdateSchema }), async (req, res, next) => {
    try {
      const params = (req as unknown as Validated<{ id: string }>).validatedParams!;
      const body = req.body as Record<string, unknown>;
      const curriculum = await svc.updateCurriculum(params.id, body);
      await writeAudit({ action: 'bteb.curriculum.updated', targetType: 'BtebCurriculum', targetId: params.id, actorId: req.auth!.id });
      return ok(res, { curriculum });
    } catch (err) { next(err); }
  });

  router.delete('/curriculums/:id', validate({ params: idParam }), async (req, res, next) => {
    try {
      const params = (req as unknown as Validated<{ id: string }>).validatedParams!;
      await svc.deleteCurriculum(params.id);
      await writeAudit({ action: 'bteb.curriculum.deleted', targetType: 'BtebCurriculum', targetId: params.id, actorId: req.auth!.id });
      return ok(res, { deleted: true });
    } catch (err) { next(err); }
  });

  /* ---- Notices ---- */
  router.get('/notices', validate({ query: noticeListQuerySchema }), async (req, res, next) => {
    try {
      const q = (req as unknown as Validated<Record<string, unknown>>).validatedQuery!;
      const { items, meta } = await svc.listNotices(q as never);
      return ok(res, { items }, 200, meta);
    } catch (err) { next(err); }
  });

  router.patch('/notices/:id/status', validate({ params: idParam, body: noticeStatusBodySchema }), async (req, res, next) => {
    try {
      const params = (req as unknown as Validated<{ id: string }>).validatedParams!;
      const { status } = req.body as { status: 'published' | 'rejected' };
      const notice = await svc.updateNoticeStatus(params.id, status);
      await writeAudit({ action: `bteb.notice.${status}`, targetType: 'BtebNotice', targetId: params.id, actorId: req.auth!.id });
      return ok(res, { notice });
    } catch (err) { next(err); }
  });

  /* ---- Result files ---- */
  router.get('/result-files', validate({ query: resultListQuerySchema }), async (req, res, next) => {
    try {
      const q = (req as unknown as Validated<Record<string, unknown>>).validatedQuery!;
      const { items, meta } = await svc.listResultFiles(q as never);
      return ok(res, { items }, 200, meta);
    } catch (err) { next(err); }
  });

  /* ---- Result records ---- */
  router.get('/records', validate({ query: recordListQuerySchema }), async (req, res, next) => {
    try {
      const q = (req as unknown as Validated<Record<string, unknown>>).validatedQuery!;
      const { items, meta } = await svc.listRecords(q as never);
      return ok(res, { items }, 200, meta);
    } catch (err) { next(err); }
  });

  /* ---- Sync jobs ---- */
  router.get('/sync-jobs', async (_req, res, next) => {
    try {
      const { items, meta } = await svc.listSyncJobs(1, 50);
      return ok(res, { items }, 200, meta);
    } catch (err) { next(err); }
  });

  /* ---- Import jobs (historical) ---- */
  router.get('/import-jobs', async (_req, res, next) => {
    try {
      const { items, meta } = await svc.listImportJobs(1, 50);
      return ok(res, { items }, 200, meta);
    } catch (err) { next(err); }
  });

  router.post('/import-jobs', validate({ body: importJobBodySchema }), async (req, res, next) => {
    try {
      const body = req.body as Record<string, unknown>;
      const job = await svc.createImportJob(body, req.auth!.id);
      await writeAudit({ action: 'bteb.import_job.created', targetType: 'BtebImportJob', targetId: String(job._id), actorId: req.auth!.id, after: { kind: job.kind, filters: job.filters } });
      return ok(res, { job }, 201);
    } catch (err) { next(err); }
  });

  router.post('/import-jobs/:id/status', validate({ params: idParam, body: importJobStatusSchema }), async (req, res, next) => {
    try {
      const params = (req as unknown as Validated<{ id: string }>).validatedParams!;
      const body = req.body as { status: 'running' | 'paused' | 'failed' };
      const job = await svc.updateImportJobStatus(params.id, body.status);
      await writeAudit({ action: `bteb.import_job.${body.status}`, targetType: 'BtebImportJob', targetId: params.id, actorId: req.auth!.id });
      return ok(res, { job });
    } catch (err) { next(err); }
  });

  /* ---- Processing errors ---- */
  router.get('/processing-errors', async (_req, res, next) => {
    try {
      const { items, meta } = await svc.listProcessingErrors(1, 50, false);
      return ok(res, { items }, 200, meta);
    } catch (err) { next(err); }
  });

  return router;
}

/**
 * Student-facing BTEB official result search (Phase D). Requires a signed-in
 * account but no admin permission — results are personal data, so access is
 * authenticated; only extracted official records are returned.
 */
export function btebPublicRoutes(env: Env) {
  const router = Router();
  router.use(requireAuth(env.JWT_ACCESS_SECRET));

  router.get('/search', validate({ query: btebSearchQuerySchema }), async (req, res, next) => {
    try {
      const q = (req as unknown as Validated<{ roll: string; registrationNo?: string; page: number; limit: number }>).validatedQuery!;
      const { items, meta } = await svc.searchRecords({ roll: q.roll, registrationNo: q.registrationNo, page: q.page, limit: q.limit });
      return ok(res, { items }, 200, meta);
    } catch (err) { next(err); }
  });

  router.get('/marksheet/:roll', validate({ params: z.object({ roll: z.string().trim().min(1).max(50) }) }), async (req, res, next) => {
    try {
      const { roll } = (req as unknown as Validated<{ roll: string }>).validatedParams!;
      return ok(res, await svc.buildMarksheet(roll));
    } catch (err) { next(err); }
  });

  router.get('/meta', async (_req, res, next) => {
    try {
      return ok(res, await svc.searchMeta());
    } catch (err) { next(err); }
  });

  return router;
}
