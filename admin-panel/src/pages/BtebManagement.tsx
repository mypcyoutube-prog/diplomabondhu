import { useState } from 'react';
import { useApiMutation, useApiQuery, mutationFn, buildQuery } from '../api/hooks';
import {
  Badge, Button, Card, EmptyState, ErrorState, Input, PageHeader, Pagination, Select, Spinner, Table
} from '../components/ui';

/* ------------------------------------------------------------------ */
/* Shared types (match backend bteb.* models — no invented fields)     */
/* ------------------------------------------------------------------ */

interface BtebNotice {
  _id: string; title: string; category: string; sourceUrl: string;
  pdfUrl?: string; publishedAt?: string; status: string; createdAt: string;
}
interface BtebResultFile {
  _id: string; sourceUrl: string; sha256: string; resultType: string;
  status: string; warnings: string[]; curriculumSlug?: string;
  examYear?: number; semester?: number; createdAt: string;
}
interface BtebRecord {
  _id: string; roll: string; name?: string; registrationNo?: string;
  cgpa?: number | null; gpa?: number | null; status?: string;
  institute?: string; technology?: string;
  subjects?: Array<{ code?: string; name?: string; grade?: string }>;
  resultFileId?: string; createdAt: string;
}
interface BtebJob {
  _id: string; kind: string; status: string; totalItems: number;
  processedItems: number; newItems: number; duplicateItems: number;
  failedItems: number; error?: string | null; filters?: Record<string, unknown>;
  createdAt: string; finishedAt?: string | null;
}
interface BtebSyncJob {
  _id: string; sourceName?: string; status: string;
  itemsFound?: number; itemsNew?: number; itemsDuplicate?: number;
  errors?: string[]; createdAt: string;
}
interface BtebProcessingError {
  _id: string; stage: string; message: string; resultFileId?: string;
  resolved: boolean; createdAt: string;
}
interface BtebCurriculum {
  _id: string; slug: string; name: string; enabled?: boolean;
  monitoringStatus?: string; lastCheckedAt?: string;
}
interface BtebSource {
  _id: string; name: string; kind: string; baseUrl: string;
  enabled?: boolean; checkIntervalMinutes?: number;
}
interface ListData<T> { items: T[] }

const TABS = [
  ['dashboard', 'Automation Dashboard'],
  ['notices', 'Notice Management'],
  ['results', 'Result Management'],
  ['import', 'Historical Import'],
  ['curriculums', 'Curriculum Management'],
  ['pdf', 'PDF Processing'],
  ['sync', 'Sync History'],
  ['failed', 'Failed Jobs'],
  ['sources', 'Source Configuration']
] as const;

type TabKey = (typeof TABS)[number][0];

function Progress({ done, total }: { done: number; total: number }) {
  const pct = total > 0 ? Math.min(100, Math.round((done / total) * 100)) : 0;
  return (
    <div className="w-40">
      <div className="h-2 rounded-full bg-slate-200 overflow-hidden">
        <div className="h-full bg-emerald-500" style={{ width: `${pct}%` }} />
      </div>
      <span className="text-xs text-slate-500">{done}/{total} ({pct}%)</span>
    </div>
  );
}

function StatusBadge({ status }: { status: string }) {
  const tone = status === 'completed' || status === 'published' || status === 'success'
    ? 'green' : status === 'running' ? 'blue' : status === 'failed' || status === 'rejected'
      ? 'red' : status === 'paused' ? 'amber' : 'slate';
  return <Badge tone={tone}>{status}</Badge>;
}

/* ------------------------------------------------------------------ */
/* 1. Automation Dashboard                                             */
/* ------------------------------------------------------------------ */
function AutomationDashboard() {
  const notices = useApiQuery<ListData<BtebNotice>>(['bteb-dash-notices'], '/bteb/admin/notices?limit=1');
  const files = useApiQuery<ListData<BtebResultFile>>(['bteb-dash-files'], '/bteb/admin/result-files?limit=1');
  const records = useApiQuery<ListData<BtebRecord>>(['bteb-dash-records'], '/bteb/admin/records?limit=1');
  const errors = useApiQuery<ListData<BtebProcessingError>>(['bteb-dash-errors'], '/bteb/admin/processing-errors?resolved=false&limit=1');
  const jobs = useApiQuery<ListData<BtebJob>>(['bteb-dash-jobs'], '/bteb/admin/import-jobs?limit=5');
  const syncs = useApiQuery<ListData<BtebSyncJob>>(['bteb-dash-syncs'], '/bteb/admin/sync-jobs');

  if (notices.isLoading || files.isLoading || records.isLoading || errors.isLoading || jobs.isLoading || syncs.isLoading) return <Spinner />;
  if (notices.isError || files.isError || records.isError || errors.isError) {
    return <ErrorState message="BTEB ড্যাশবোর্ড ডেটা আনা যায়নি" />;
  }

  const stats: Array<[string, number | string, string]> = [
    ['Total Notices', notices.data?.meta?.total ?? 0, 'bteb.gov.bd থেকে সংগৃহীত'],
    ['Result PDFs', files.data?.meta?.total ?? 0, 'গেজেট PDF ফাইল'],
    ['Extracted Records', records.data?.meta?.total ?? 0, 'শিক্ষার্থী রেজাল্ট রেকর্ড'],
    ['Pending Processing Errors', errors.data?.meta?.total ?? 0, 'সমাধান হয়নি (unresolved)']
  ];
  const lastJob = jobs.data?.data?.items?.[0];
  const lastSync = syncs.data?.data?.items?.[0];

  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
        {stats.map(([label, value, sub]) => (
          <Card key={label}>
            <div className="text-2xl font-bold text-slate-800">{String(value)}</div>
            <div className="text-sm font-medium text-slate-600">{label}</div>
            <div className="text-xs text-slate-400">{sub}</div>
          </Card>
        ))}
      </div>
      <Card>
        <h3 className="font-semibold mb-2">Last Historical Import Job</h3>
        {lastJob ? (
          <div className="flex flex-wrap items-center gap-3 text-sm">
            <StatusBadge status={lastJob.status} />
            <span className="font-medium">{lastJob.kind}</span>
            <Progress done={lastJob.processedItems} total={lastJob.totalItems} />
            <span className="text-emerald-600">new: {lastJob.newItems}</span>
            <span className="text-slate-500">duplicate: {lastJob.duplicateItems}</span>
            <span className={lastJob.failedItems > 0 ? 'text-red-600' : 'text-slate-500'}>failed: {lastJob.failedItems}</span>
            <span className="text-slate-400 text-xs">{new Date(lastJob.createdAt).toLocaleString()}</span>
          </div>
        ) : <EmptyState message="এখনো কোনো import job চলেনি" />}
      </Card>
      <Card>
        <h3 className="font-semibold mb-2">Last Sync (Python service → Node)</h3>
        {lastSync ? (
          <div className="flex flex-wrap items-center gap-3 text-sm">
            <StatusBadge status={lastSync.status} />
            <span className="font-medium">{lastSync.sourceName ?? lastSync._id}</span>
            <span>found: {lastSync.itemsFound ?? '-'}</span>
            <span className="text-emerald-600">new: {lastSync.itemsNew ?? '-'}</span>
            <span className="text-slate-500">duplicate: {lastSync.itemsDuplicate ?? '-'}</span>
            <span className="text-slate-400 text-xs">{new Date(lastSync.createdAt).toLocaleString()}</span>
          </div>
        ) : <EmptyState message="এখনো কোনো sync হয়নি" />}
      </Card>
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* 2. Notice Management                                                */
/* ------------------------------------------------------------------ */
function NoticeManagement() {
  const [page, setPage] = useState(1);
  const [status, setStatus] = useState('');
  const [q, setQ] = useState('');
  const path = `/bteb/admin/notices${buildQuery({ page, limit: 10, status: status || undefined, q: q || undefined })}`;
  const list = useApiQuery<ListData<BtebNotice>>(['bteb-notices', page, status, q], path);
  const setStatusMut = useApiMutation(
    (v: { id: string; status: 'published' | 'rejected' }) =>
      mutationFn(`/bteb/admin/notices/${v.id}/status`, 'PATCH', { status: v.status })(),
    [['bteb-notices'], ['bteb-dash-notices']]
  );

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap gap-3 items-end">
        <div className="w-48"><Select label="Status" value={status} onChange={(v) => { setStatus(v); setPage(1); }}
          options={[{ value: '', label: 'All' }, { value: 'pending', label: 'Pending' }, { value: 'published', label: 'Published' }, { value: 'rejected', label: 'Rejected' }]} /></div>
        <div className="w-72"><Input label="Search title" value={q} onChange={(v) => { setQ(v); setPage(1); }} /></div>
      </div>
      {list.isLoading ? <Spinner /> : list.isError ? <ErrorState message="নোটিশ আনা যায়নি" /> : (
        <>
          <Table head={['Title', 'Category', 'Published', 'Status', 'Actions']}>
            {(list.data?.data?.items ?? []).map((n) => (
              <tr key={n._id}>
                <td className="max-w-md"><a href={n.sourceUrl} target="_blank" rel="noreferrer" className="text-blue-600 hover:underline line-clamp-2">{n.title}</a></td>
                <td><Badge>{n.category}</Badge></td>
                <td className="text-xs text-slate-500">{n.publishedAt ? new Date(n.publishedAt).toLocaleDateString() : '-'}</td>
                <td><StatusBadge status={n.status} /></td>
                <td className="space-x-2 whitespace-nowrap">
                  <Button variant="secondary" disabled={n.status === 'published' || setStatusMut.isPending}
                    onClick={() => setStatusMut.mutate({ id: n._id, status: 'published' })}>Publish</Button>
                  <Button variant="danger" disabled={n.status === 'rejected' || setStatusMut.isPending}
                    onClick={() => setStatusMut.mutate({ id: n._id, status: 'rejected' })}>Reject</Button>
                </td>
              </tr>
            ))}
          </Table>
          <Pagination page={page} limit={10} total={list.data?.meta?.total ?? 0} onPage={setPage} />
        </>
      )}
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* 3. Result Management (files + records browser)                      */
/* ------------------------------------------------------------------ */
function ResultManagement() {
  const [page, setPage] = useState(1);
  const [roll, setRoll] = useState('');
  const files = useApiQuery<ListData<BtebResultFile>>(['bteb-files'], '/bteb/admin/result-files?limit=10');
  const recordsPath = `/bteb/admin/records${buildQuery({ page, limit: 10, roll: roll || undefined })}`;
  const records = useApiQuery<ListData<BtebRecord>>(['bteb-records', page, roll], recordsPath);

  return (
    <div className="space-y-6">
      <div>
        <h3 className="font-semibold mb-2">Imported Gazette PDFs</h3>
        {files.isLoading ? <Spinner /> : files.isError ? <ErrorState message="ফাইল আনা যায়নি" /> : (
          <Table head={['Source URL', 'SHA-256', 'Type', 'Status', 'Warnings']}>
            {(files.data?.data?.items ?? []).map((f) => (
              <tr key={f._id}>
                <td className="max-w-sm"><a href={f.sourceUrl} target="_blank" rel="noreferrer" className="text-blue-600 hover:underline text-xs break-all">{f.sourceUrl}</a></td>
                <td className="text-xs font-mono">{f.sha256.slice(0, 12)}…</td>
                <td><Badge>{f.resultType}</Badge></td>
                <td><StatusBadge status={f.status} /></td>
                <td>{f.warnings?.length > 0 ? <Badge tone="amber">{f.warnings.length}</Badge> : <span className="text-slate-400">0</span>}</td>
              </tr>
            ))}
          </Table>
        )}
      </div>
      <div>
        <h3 className="font-semibold mb-2">Extracted Records</h3>
        <div className="w-60 mb-2"><Input label="Filter by roll" value={roll} onChange={(v) => { setRoll(v); setPage(1); }} /></div>
        {records.isLoading ? <Spinner /> : records.isError ? <ErrorState message="রেকর্ড আনা যায়নি" /> : (
          <>
            <Table head={['Roll', 'Name', 'GPA/CGPA', 'Status', 'Institute']}>
              {(records.data?.data?.items ?? []).map((r) => (
                <tr key={r._id}>
                  <td className="font-mono">{r.roll}</td>
                  <td className="max-w-xs truncate">{r.name ?? '-'}</td>
                  <td>{r.cgpa ?? r.gpa ?? '-'}</td>
                  <td>{r.status ?? '-'}</td>
                  <td className="max-w-xs truncate text-slate-500">{r.institute ?? '-'}</td>
                </tr>
              ))}
            </Table>
            <Pagination page={page} limit={10} total={records.data?.meta?.total ?? 0} onPage={setPage} />
          </>
        )}
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* 4. Historical Import                                                */
/* ------------------------------------------------------------------ */
function HistoricalImport() {
  const [kind, setKind] = useState('notices');
  const [reparse, setReparse] = useState(false);
  const jobs = useApiQuery<ListData<BtebJob>>(['bteb-jobs'], '/bteb/admin/import-jobs?limit=20');
  const createJob = useApiMutation(
    () => mutationFn('/bteb/admin/import-jobs', 'POST', { kind, filters: reparse ? { reparse: true } : undefined })(),
    [['bteb-jobs']]
  );
  const setJobStatus = useApiMutation(
    (v: { id: string; status: 'running' | 'paused' | 'failed' }) => mutationFn(`/bteb/admin/import-jobs/${v.id}/status`, 'POST', { status: v.status })(),
    [['bteb-jobs']]
  );

  return (
    <div className="space-y-3">
      <Card>
        <h3 className="font-semibold mb-2">Start Historical Import</h3>
        <p className="text-xs text-slate-500 mb-3">
          Job তৈরি হবে এবং Python result service (port 8300) চালু থাকলে সেটি এটি প্রসেস করবে।
          চালু করতে: <code className="bg-slate-100 px-1 rounded">POST http://127.0.0.1:8300/import/run</code> — body: {'{'}&quot;importJobId&quot;: &lt;নিচের টেবিলের নতুন job-এর id&gt;{'}'}
        </p>
        <div className="flex flex-wrap gap-3 items-end">
          <div className="w-48"><Select label="Kind" value={kind} onChange={setKind}
            options={[{ value: 'notices', label: 'Notices' }, { value: 'results', label: 'Results' }]} /></div>
          <label className="flex items-center gap-2 text-sm pb-2">
            <input type="checkbox" checked={reparse} onChange={(e) => setReparse(e.target.checked)} />
            Reparse already-imported PDFs
          </label>
          <Button disabled={createJob.isPending} onClick={() => createJob.mutate()}>
            {createJob.isPending ? 'Creating…' : 'Create Import Job'}
          </Button>
          {createJob.isError && <span className="text-red-600 text-sm">{(createJob.error as Error).message}</span>}
        </div>
      </Card>
      {jobs.isLoading ? <Spinner /> : jobs.isError ? <ErrorState message="Job আনা যায়নি" /> : (
        <Table head={['Kind', 'Status', 'Progress', 'New / Dup / Failed', 'Created', 'Actions']}>
          {(jobs.data?.data?.items ?? []).map((j) => (
            <tr key={j._id}>
              <td><Badge>{j.kind}</Badge></td>
              <td><StatusBadge status={j.status} /></td>
              <td><Progress done={j.processedItems} total={j.totalItems} /></td>
              <td className="text-sm">
                <span className="text-emerald-600">{j.newItems}</span> / {j.duplicateItems} /{' '}
                <span className={j.failedItems > 0 ? 'text-red-600 font-semibold' : ''}>{j.failedItems}</span>
              </td>
              <td className="text-xs text-slate-500">{new Date(j.createdAt).toLocaleString()}</td>
              <td className="space-x-2 whitespace-nowrap">
                {j.status === 'running' && (
                  <Button variant="secondary" disabled={setJobStatus.isPending}
                    onClick={() => setJobStatus.mutate({ id: j._id, status: 'paused' })}>Pause</Button>
                )}
                {j.status === 'paused' && (
                  <Button variant="secondary" disabled={setJobStatus.isPending}
                    onClick={() => setJobStatus.mutate({ id: j._id, status: 'running' })}>Resume</Button>
                )}
              </td>
            </tr>
          ))}
        </Table>
      )}
      {jobs.data?.data?.items?.some((j) => j.error) && (
        <Card><p className="text-sm text-red-600">সর্বশেষ job error: {jobs.data.data.items.find((j) => j.error)?.error}</p></Card>
      )}
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* 5. Curriculum Management                                            */
/* ------------------------------------------------------------------ */
function CurriculumManagement() {
  const list = useApiQuery<ListData<BtebCurriculum>>(['bteb-curriculums'], '/bteb/admin/curriculums');
  const [slug, setSlug] = useState('');
  const [name, setName] = useState('');
  const create = useApiMutation(
    () => mutationFn('/bteb/admin/curriculums', 'POST', { slug, name })(),
    [['bteb-curriculums']]
  );
  const remove = useApiMutation(
    (id: string) => mutationFn(`/bteb/admin/curriculums/${id}`, 'DELETE')(),
    [['bteb-curriculums']]
  );

  return (
    <div className="space-y-4">
      <Card>
        <h3 className="font-semibold mb-2">Add Curriculum</h3>
        <div className="flex flex-wrap gap-3 items-end">
          <div className="w-64"><Input label="Slug (e.g. diploma-in-engineering)" value={slug} onChange={setSlug} /></div>
          <div className="w-72"><Input label="Name" value={name} onChange={setName} /></div>
          <Button disabled={create.isPending || !slug || !name} onClick={() => create.mutate()}>Add</Button>
          {create.isError && <span className="text-red-600 text-sm">{(create.error as Error).message}</span>}
        </div>
      </Card>
      {list.isLoading ? <Spinner /> : list.isError ? <ErrorState message="আনা যায়নি" /> : (
        <Table head={['Slug', 'Name', 'Monitoring', 'Actions']}>
          {(list.data?.data?.items ?? []).map((c) => (
            <tr key={c._id}>
              <td className="font-mono text-sm">{c.slug}</td>
              <td>{c.name}</td>
              <td><Badge>{c.monitoringStatus ?? 'unknown'}</Badge></td>
              <td><Button variant="danger" disabled={remove.isPending} onClick={() => remove.mutate(c._id)}>Delete</Button></td>
            </tr>
          ))}
        </Table>
      )}
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* 6. PDF Processing (warnings + errors)                               */
/* ------------------------------------------------------------------ */
function PdfProcessing() {
  const [errPage, setErrPage] = useState(1);
  const files = useApiQuery<ListData<BtebResultFile>>(['bteb-pdf-files'], '/bteb/admin/result-files?limit=20');
  const errorsPath = `/bteb/admin/processing-errors${buildQuery({ page: errPage, limit: 10 })}`;
  const errors = useApiQuery<ListData<BtebProcessingError>>(['bteb-pdf-errors', errPage], errorsPath);

  return (
    <div className="space-y-6">
      <div>
        <h3 className="font-semibold mb-2">PDF Files & Warnings</h3>
        {files.isLoading ? <Spinner /> : files.isError ? <ErrorState message="আনা যায়নি" /> : (
          <Table head={['Source', 'Status', 'Warnings', 'Imported']}>
            {(files.data?.data?.items ?? []).map((f) => (
              <tr key={f._id}>
                <td className="max-w-sm truncate text-xs">{f.sourceUrl}</td>
                <td><StatusBadge status={f.status} /></td>
                <td>{f.warnings?.length > 0
                  ? <span className="text-amber-600 text-xs">{f.warnings.slice(0, 2).join('; ')}</span>
                  : <span className="text-slate-400">—</span>}</td>
                <td className="text-xs text-slate-500">{new Date(f.createdAt).toLocaleDateString()}</td>
              </tr>
            ))}
          </Table>
        )}
      </div>
      <div>
        <h3 className="font-semibold mb-2">Processing Errors</h3>
        {errors.isLoading ? <Spinner /> : errors.isError ? <ErrorState message="আনা যায়নি" /> : (
          <>
            <Table head={['Stage', 'Message', 'Resolved', 'When']}>
              {(errors.data?.data?.items ?? []).map((e) => (
                <tr key={e._id}>
                  <td><Badge tone="amber">{e.stage}</Badge></td>
                  <td className="max-w-lg text-xs break-all">{e.message}</td>
                  <td>{e.resolved ? <Badge tone="green">resolved</Badge> : <Badge tone="red">open</Badge>}</td>
                  <td className="text-xs text-slate-500">{new Date(e.createdAt).toLocaleString()}</td>
                </tr>
              ))}
            </Table>
            <Pagination page={errPage} limit={10} total={errors.data?.meta?.total ?? 0} onPage={setErrPage} />
          </>
        )}
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* 7. Sync History                                                     */
/* ------------------------------------------------------------------ */
function SyncHistory() {
  const list = useApiQuery<ListData<BtebSyncJob>>(['bteb-syncs'], '/bteb/admin/sync-jobs');
  if (list.isLoading) return <Spinner />;
  if (list.isError) return <ErrorState message="আনা যায়নি" />;
  return (
    <Table head={['Source', 'Status', 'Found', 'New', 'Duplicate', 'When']}>
      {(list.data?.data?.items ?? []).map((s) => (
        <tr key={s._id}>
          <td>{s.sourceName ?? '-'}</td>
          <td><StatusBadge status={s.status} /></td>
          <td>{s.itemsFound ?? '-'}</td>
          <td className="text-emerald-600">{s.itemsNew ?? '-'}</td>
          <td className="text-slate-500">{s.itemsDuplicate ?? '-'}</td>
          <td className="text-xs text-slate-500">{new Date(s.createdAt).toLocaleString()}</td>
        </tr>
      ))}
    </Table>
  );
}

/* ------------------------------------------------------------------ */
/* 8. Failed Jobs                                                      */
/* ------------------------------------------------------------------ */
function FailedJobs() {
  const jobs = useApiQuery<ListData<BtebJob>>(['bteb-jobs'], '/bteb/admin/import-jobs?limit=50');
  const errors = useApiQuery<ListData<BtebProcessingError>>(['bteb-pdf-errors'], '/bteb/admin/processing-errors?resolved=false&limit=20');
  if (jobs.isLoading || errors.isLoading) return <Spinner />;
  if (jobs.isError || errors.isError) return <ErrorState message="আনা যায়নি" />;

  const failed = (jobs.data?.data?.items ?? []).filter((j) => j.failedItems > 0 || j.status === 'failed' || j.error);
  const openErrors = errors.data?.data?.items ?? [];

  return (
    <div className="space-y-6">
      <div>
        <h3 className="font-semibold mb-2">Jobs With Failures</h3>
        {failed.length === 0 ? <EmptyState message="কোনো failed job নেই 🎉" /> : (
          <Table head={['Kind', 'Status', 'Failed', 'Error', 'Created']}>
            {failed.map((j) => (
              <tr key={j._id}>
                <td><Badge>{j.kind}</Badge></td>
                <td><StatusBadge status={j.status} /></td>
                <td className="text-red-600 font-semibold">{j.failedItems}</td>
                <td className="max-w-md text-xs break-all text-red-600">{j.error ?? '-'}</td>
                <td className="text-xs text-slate-500">{new Date(j.createdAt).toLocaleString()}</td>
              </tr>
            ))}
          </Table>
        )}
      </div>
      <div>
        <h3 className="font-semibold mb-2">Open Processing Errors</h3>
        {openErrors.length === 0 ? <EmptyState message="কোনো open error নেই 🎉" /> : (
          <Table head={['Stage', 'Message', 'When']}>
            {openErrors.map((e) => (
              <tr key={e._id}>
                <td><Badge tone="amber">{e.stage}</Badge></td>
                <td className="max-w-lg text-xs break-all">{e.message}</td>
                <td className="text-xs text-slate-500">{new Date(e.createdAt).toLocaleString()}</td>
              </tr>
            ))}
          </Table>
        )}
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* 9. Source Configuration                                             */
/* ------------------------------------------------------------------ */
function SourceConfiguration() {
  const list = useApiQuery<ListData<BtebSource>>(['bteb-sources'], '/bteb/admin/sources?limit=50');
  const [name, setName] = useState('');
  const [kind, setKind] = useState('notices');
  const [baseUrl, setBaseUrl] = useState('https://bteb.gov.bd');
  const [listUrls, setListUrls] = useState('https://bteb.gov.bd/pages/notices');
  const create = useApiMutation(
    () => mutationFn('/bteb/admin/sources', 'POST', {
      name, kind, baseUrl, listUrls: listUrls.split('\n').map((s) => s.trim()).filter(Boolean)
    })(),
    [['bteb-sources']]
  );
  const remove = useApiMutation((id: string) => mutationFn(`/bteb/admin/sources/${id}`, 'DELETE')(), [['bteb-sources']]);

  return (
    <div className="space-y-4">
      <Card>
        <h3 className="font-semibold mb-2">Add Official Source</h3>
        <div className="flex flex-wrap gap-3 items-end">
          <div className="w-56"><Input label="Name" value={name} onChange={setName} /></div>
          <div className="w-40"><Select label="Kind" value={kind} onChange={setKind}
            options={[{ value: 'notices', label: 'Notices' }, { value: 'results', label: 'Results' }]} /></div>
          <div className="w-64"><Input label="Base URL" value={baseUrl} onChange={setBaseUrl} /></div>
          <div className="w-72"><Input label="List URLs (one per line)" value={listUrls} onChange={setListUrls} /></div>
          <Button disabled={create.isPending || !name} onClick={() => create.mutate()}>Add</Button>
          {create.isError && <span className="text-red-600 text-sm">{(create.error as Error).message}</span>}
        </div>
      </Card>
      {list.isLoading ? <Spinner /> : list.isError ? <ErrorState message="আনা যায়নি" /> : (
        <Table head={['Name', 'Kind', 'Base URL', 'Interval (min)', 'Actions']}>
          {(list.data?.data?.items ?? []).map((s) => (
            <tr key={s._id}>
              <td className="font-medium">{s.name}</td>
              <td><Badge>{s.kind}</Badge></td>
              <td className="text-xs text-slate-500">{s.baseUrl}</td>
              <td>{s.checkIntervalMinutes ?? '-'}</td>
              <td><Button variant="danger" disabled={remove.isPending} onClick={() => remove.mutate(s._id)}>Delete</Button></td>
            </tr>
          ))}
        </Table>
      )}
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* Page shell                                                          */
/* ------------------------------------------------------------------ */
const SUBTITLES: Record<TabKey, string> = {
  dashboard: 'Automation-এর সামগ্রিক অবস্থা — সব সংখ্যা সরাসরি ডেটাবেস থেকে',
  notices: 'BTEB নোটিশ প্রকাশ/বাতিল (ingested notices pending থাকে)',
  results: 'ইমপোর্ট হওয়া গেজেট PDF ও extracted রেকর্ড ব্রাউজ',
  import: 'ঐতিহাসিক নোটিশ/রেজাল্ট import job তৈরি, pause/resume, progress',
  curriculums: 'কোন কোন শিক্ষাক্রম monitor হবে',
  pdf: 'PDF processing-এর warning ও error লগ',
  sync: 'Python service-এর sync ইতিহাস',
  failed: 'ব্যর্থ job ও খোলা error-গুলো',
  sources: 'BTEB official source URL কনফিগারেশন'
};

export default function BtebManagementPage() {
  const [tab, setTab] = useState<TabKey>('dashboard');
  return (
    <div>
      <PageHeader title="BTEB Management" subtitle={SUBTITLES[tab]} />
      <div className="flex flex-wrap gap-2 mb-4">
        {TABS.map(([key, label]) => (
          <button key={key} onClick={() => setTab(key)}
            className={`px-3 py-1.5 rounded-full text-sm font-medium transition-colors ${
              tab === key ? 'bg-emerald-600 text-white' : 'bg-slate-100 text-slate-600 hover:bg-slate-200'
            }`}>
            {label}
          </button>
        ))}
      </div>
      {tab === 'dashboard' && <AutomationDashboard />}
      {tab === 'notices' && <NoticeManagement />}
      {tab === 'results' && <ResultManagement />}
      {tab === 'import' && <HistoricalImport />}
      {tab === 'curriculums' && <CurriculumManagement />}
      {tab === 'pdf' && <PdfProcessing />}
      {tab === 'sync' && <SyncHistory />}
      {tab === 'failed' && <FailedJobs />}
      {tab === 'sources' && <SourceConfiguration />}
    </div>
  );
}
