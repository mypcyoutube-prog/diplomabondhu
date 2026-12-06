import type { NextFunction, Request, Response } from 'express';
import { serviceUnavailable, unauthenticated } from '../core/errors';

/**
 * Shared-secret auth for the Python result/automation service.
 *
 * The BTEB monitor (Python) calls Node ingest endpoints with
 * `Authorization: Bearer <RESULT_SERVICE_TOKEN>`. Admin/student traffic uses
 * JWT (requireAuth) and never passes through here.
 *
 * - Token not configured on the Node side -> 503 (ingest deliberately disabled,
 *   never fail-open).
 * - Missing/mismatched token -> 401.
 */
export function requireServiceToken(configuredToken: string) {
  return (req: Request, _res: Response, next: NextFunction) => {
    if (!configuredToken) {
      return next(serviceUnavailable('Ingest is disabled: RESULT_SERVICE_TOKEN is not configured'));
    }
    const header = req.headers.authorization;
    if (!header?.startsWith('Bearer ') || header.slice(7) !== configuredToken) {
      return next(unauthenticated('Invalid service token'));
    }
    next();
  };
}
