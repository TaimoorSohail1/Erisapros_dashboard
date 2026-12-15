import {
  AlertTriangle,
  Building2,
  Calendar,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Eye,
  FileText,
  HelpCircle,
  Search,
  Trash2,
  X,
  XCircle,
} from "lucide-react";
import { type ReactNode, useEffect, useMemo, useRef, useState } from "react";
import { Link } from "../router";
import { deleteFiling, getDashboardCompany, getDashboardPage, type DashboardCompanySummary, type DashboardPageResponse } from "../api";
import type { Filing, FilingStatus, FTWAutomationStatus, ScheduleAContractType } from "../types";
import { StatusBadge } from "../ui/StatusBadge";
import { InlineLoader, Skeleton } from "../ui/Loading";
import { useDialogFocus } from "../ui/useDialogFocus";
import { useFTWilliamsFailures } from "../ui/ftWilliamsNotificationStore";
import { formatFilingDisplayName, percent } from "../utils";

type StatusFilter = "ALL" | FilingStatus;
type DateFilter = "ALL" | "TODAY" | "LAST_7" | "LAST_30";
type ContractTypeFilter = "ALL" | ScheduleAContractType;
type LifecycleFilter = "ACTIVE" | "COMPLETED" | "ALL";
type DashboardToast = {
  message: string;
  title: string;
  tone: "error" | "success";
} | null;
const DASHBOARD_REVIEW_FIELD_TOTAL = 61;
const DASHBOARD_ACTIVE_POLL_MS = 15_000;
const DASHBOARD_IDLE_POLL_MS = 30_000;
const DASHBOARD_EXPANDED_GROUPS_KEY = "erisapros.dashboard.expanded-company-groups";

type DashboardCompanyGroup = {
  key: string;
  name: string;
  filings: Filing[];
  summary?: DashboardCompanySummary;
};

export function DashboardPage() {
  const [filings, setFilings] = useState<Filing[]>([]);
  const [initialLoading, setInitialLoading] = useState(true);
  const [message, setMessage] = useState("");
  const [search, setSearch] = useState("");
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("ALL");
  const [dateFilter, setDateFilter] = useState<DateFilter>("ALL");
  const [contractTypeFilter, setContractTypeFilter] = useState<ContractTypeFilter>("ALL");
  const [lifecycleFilter, setLifecycleFilter] = useState<LifecycleFilter>("ALL");
  const ftwFailuresState = useFTWilliamsFailures();
  const ftwFailureCount = ftwFailuresState.data.total;
  const [rowsLimit, setRowsLimit] = useState(25);
  const [currentPage, setCurrentPage] = useState(1);
  const [expandedGroupKeys, setExpandedGroupKeys] = useState<Set<string>>(readExpandedCompanyGroups);
  const [toast, setToast] = useState<DashboardToast>(null);
  const [deleteTarget, setDeleteTarget] = useState<Filing | null>(null);
  const [deleteError, setDeleteError] = useState("");
  const [deletingFilingId, setDeletingFilingId] = useState<string | null>(null);
  const previousFilingsRef = useRef<Filing[] | null>(null);
  const [dashboard, setDashboard] = useState<DashboardPageResponse | null>(null);
  const [retry, setRetry] = useState(0);
  const [companyLoading, setCompanyLoading] = useState(false);
  const [companyErrors, setCompanyErrors] = useState<Record<string, string>>({});
  const filterParams = useMemo(() => {
    const params = new URLSearchParams({ search, status: statusFilter, contract: contractTypeFilter, lifecycle: lifecycleFilter });
    if (dateFilter !== "ALL") {
      const since = new Date();
      since.setHours(0, 0, 0, 0);
      if (dateFilter !== "TODAY") since.setDate(since.getDate() - (dateFilter === "LAST_7" ? 6 : 29));
      params.set("since", since.toISOString());
    }
    return params.toString();
  }, [search, statusFilter, contractTypeFilter, lifecycleFilter, dateFilter]);

  useEffect(() => {
    let active = true;
    let requestInFlight = false;
    let timer: number | undefined;
    const controller = new AbortController();

    async function load({ announceChanges = false }: { announceChanges?: boolean } = {}) {
      if (requestInFlight) return;
      requestInFlight = true;
      let nextPollMs = DASHBOARD_IDLE_POLL_MS;
      try {
        const params = new URLSearchParams(filterParams);
        params.set("page", String(currentPage));
        params.set("page_size", String(rowsLimit));
        const result = await getDashboardPage(params, controller.signal);
        if (!active) return;
        setDashboard(result);
        setMessage("");
        nextPollMs = result.companies.some((group) => group.summary.automation_active)
          ? DASHBOARD_ACTIVE_POLL_MS
          : DASHBOARD_IDLE_POLL_MS;
      } catch (error) {
        if (active) setMessage(error instanceof Error ? error.message : "Could not load filings");
      } finally {
        requestInFlight = false;
        if (active) setInitialLoading(false);
        if (active) timer = window.setTimeout(() => void load({ announceChanges: true }), nextPollMs);
      }
    }

    void load();
    return () => {
      active = false;
      controller.abort();
      if (timer) window.clearTimeout(timer);
    };
  }, [filterParams, currentPage, rowsLimit, retry]);

  const totalCompanies = dashboard?.total_companies || 0;
  const totalFilings = dashboard?.total_filings || 0;
  const totals = dashboard?.totals || { companies: 0, filings: 0, needs_review: 0, ready_to_send: 0 };
  const totalPages = Math.max(1, Math.ceil(totalCompanies / rowsLimit));
  const pageStartIndex = totalCompanies ? ((dashboard?.page || 1) - 1) * rowsLimit : 0;
  const pageEndIndex = Math.min(pageStartIndex + rowsLimit, totalCompanies);
  const visibleGroups: DashboardCompanyGroup[] = (dashboard?.companies || []).map((group) => ({
    ...group, filings: filings.filter((filing) => filingCompanyGroupKey(filing) === group.key),
  }));

  useEffect(() => {
    let active = true;
    const controller = new AbortController();
    const keys = (dashboard?.companies || []).filter((group) => expandedGroupKeys.has(group.key)).map((group) => group.key);
    if (!keys.length) { setCompanyLoading(false); return; }
    setCompanyLoading(true);
    setCompanyErrors({});
    async function loadCompanies() {
      const results = new Map<string, Filing[]>();
      const pending = [...keys];
      // Expanding a page must not start 50 simultaneous requests.
      await Promise.all(Array.from({ length: Math.min(4, keys.length) }, async () => {
        while (active && pending.length) {
          const key = pending.shift()!;
          const params = new URLSearchParams(filterParams);
          params.set("company_key", key);
          try {
            const rows = await getDashboardCompany(params, controller.signal);
            if (active) results.set(key, rows);
          } catch (error) {
            if (active) setCompanyErrors((current) => ({ ...current, [key]: error instanceof Error ? error.message : "Could not load company filings" }));
          }
        }
      }));
      if (active) {
        setFilings((current) => [...current.filter((f) => !results.has(filingCompanyGroupKey(f))), ...[...results.values()].flat()]);
        setCompanyLoading(false);
      }
    }
    void loadCompanies();
    return () => { active = false; controller.abort(); };
  }, [dashboard, expandedGroupKeys, filterParams, retry]);

  useEffect(() => {
    setCurrentPage(1);
  }, [search, statusFilter, dateFilter, contractTypeFilter, lifecycleFilter, rowsLimit]);

  useEffect(() => {
    if (dashboard) setCurrentPage((page) => Math.min(page, totalPages));
  }, [dashboard, totalPages]);

  useEffect(() => {
    try {
      window.sessionStorage.setItem(DASHBOARD_EXPANDED_GROUPS_KEY, JSON.stringify([...expandedGroupKeys]));
    } catch {
      // Session storage is optional; expansion still works for the current render session.
    }
  }, [expandedGroupKeys]);

  useEffect(() => {
    if (!toast) return;
    const timer = window.setTimeout(() => setToast(null), 6500);
    return () => window.clearTimeout(timer);
  }, [toast]);

  async function handleDeleteFiling() {
    if (!deleteTarget?.id) return;
    const target = deleteTarget;
    setDeletingFilingId(target.id);
    setDeleteError("");
    try {
      await deleteFiling(target.id);
      setFilings((current) => {
        const next = current.filter((filing) => filing.id !== target.id);
        previousFilingsRef.current = next;
        return next;
      });
      setToast({
        tone: "success",
        title: "Filing removed",
        message: `${formatFilingDisplayName(target.file_name)} was removed from ERISAPros only. ShareFile was not changed.`,
      });
      setDeleteTarget(null);
      setRetry((value) => value + 1);
    } catch (error) {
      const message = error instanceof Error ? error.message : "Could not remove this filing from the dashboard.";
      setDeleteError(message);
      setToast({ tone: "error", title: "Delete failed", message });
    } finally {
      setDeletingFilingId(null);
    }
  }

  function toggleCompanyGroup(groupKey: string) {
    setExpandedGroupKeys((current) => {
      const next = new Set(current);
      if (next.has(groupKey)) next.delete(groupKey);
      else next.add(groupKey);
      return next;
    });
  }

  function expandVisibleGroups() {
    setExpandedGroupKeys((current) => new Set([...current, ...visibleGroups.map((group) => group.key)]));
  }

  function collapseVisibleGroups() {
    const visibleKeys = new Set(visibleGroups.map((group) => group.key));
    setExpandedGroupKeys((current) => new Set([...current].filter((key) => !visibleKeys.has(key))));
  }

  return (
    <div className="dashboard-page dashboard-v3 dashboard-ops">
      {toast ? <DashboardToastMessage toast={toast} onClose={() => setToast(null)} /> : null}
      {deleteTarget ? (
        <DeleteFilingModal
          error={deleteError}
          filing={deleteTarget}
          isDeleting={deletingFilingId === deleteTarget.id}
          onCancel={() => {
            if (deletingFilingId) return;
            setDeleteError("");
            setDeleteTarget(null);
          }}
          onConfirm={handleDeleteFiling}
        />
      ) : null}
      <section className="dashboard-kpi-grid" aria-label="Filing overview">
        <DashboardKpi loading={!ftwFailuresState.updatedAt && ftwFailuresState.loading} icon={<XCircle size={24} />} value={ftwFailureCount} label="FT Williams Failed" tone="danger" featured={ftwFailureCount > 0} note={ftwFailureCount ? "Needs attention" : "Clear"} />
        <DashboardKpi loading={initialLoading} icon={<HelpCircle size={24} />} value={totals.needs_review} label="Needs Review" tone="warn" note={totals.filings ? `${Math.round((totals.needs_review / totals.filings) * 100)}% of total` : "0% of total"} />
        <DashboardKpi loading={initialLoading} icon={<CheckCircle2 size={24} />} value={totals.ready_to_send} label="Ready to Send" tone="ready" note={totals.filings ? `${Math.round((totals.ready_to_send / totals.filings) * 100)}% of total` : "0% of total"} />
        <DashboardKpi loading={initialLoading} icon={<FileText size={24} />} value={totals.filings} label="Total Filings" tone="info" note="Tracked packages" />
      </section>

      {message ? <div className="dashboard-message card">{message} <button className="button secondary" onClick={() => setRetry((value) => value + 1)}>Retry</button></div> : null}

      <div className="dashboard-workbench">
        <section className="dashboard-table-panel card">
          <div className="dashboard-table-head">
            <div>
              <h2>Companies &amp; Filings</h2>
              <p>{initialLoading ? "Loading ShareFile packages…" : `${totals.companies} compan${totals.companies === 1 ? "y" : "ies"} · ${totals.filings} filing${totals.filings === 1 ? "" : "s"}`}</p>
            </div>
            <div className="dashboard-table-controls">
              <FilterDropdown
                label="View"
                value={lifecycleFilter}
                options={[
                  { value: "ALL", label: "All filings" },
                  { value: "ACTIVE", label: "Active" },
                  { value: "COMPLETED", label: "Completed" },
                ]}
                onChange={(value) => setLifecycleFilter(value as LifecycleFilter)}
              />
              <label className="dashboard-search">
                <Search size={17} />
                <span>Search</span>
                <input value={search} onChange={(event) => setSearch(event.target.value)} placeholder="Search filings, plan, EIN, client..." />
              </label>
              <FilterDropdown
                label="Status"
                value={statusFilter}
                options={[
                  { value: "ALL", label: "All statuses" },
                  { value: "NEEDS_REVIEW", label: "Needs review" },
                  { value: "READY_FOR_APPROVAL", label: "Ready" },
                  { value: "APPROVED", label: "Approved" },
                  { value: "FAILED", label: "Failed" },
                  { value: "REJECTED", label: "Rejected" },
                ]}
                onChange={(value) => setStatusFilter(value as StatusFilter)}
              />
              <FilterDropdown
                icon={<Calendar size={16} />}
                label="Date"
                value={dateFilter}
                options={[
                  { value: "ALL", label: "All time" },
                  { value: "TODAY", label: "Today" },
                  { value: "LAST_7", label: "Last 7 days" },
                  { value: "LAST_30", label: "Last 30 days" },
                ]}
                onChange={(value) => setDateFilter(value as DateFilter)}
              />
              <FilterDropdown
                label="Contract"
                value={contractTypeFilter}
                options={[
                  { value: "ALL", label: "All contract types" },
                  { value: "EXPERIENCE_RATED", label: "Experience rated" },
                  { value: "NONEXPERIENCE_RATED", label: "Nonexperience rated" },
                  { value: "NEEDS_REVIEW", label: "Needs review" },
                  { value: "UNKNOWN", label: "Unknown" },
                ]}
                onChange={(value) => setContractTypeFilter(value as ContractTypeFilter)}
              />
              <FilterDropdown
                label="Show"
                value={String(rowsLimit)}
                options={[
                  { value: "10", label: "10" },
                  { value: "25", label: "25" },
                  { value: "50", label: "50" },
                ]}
                compact
                onChange={(value) => setRowsLimit(Number(value))}
              />
              <div className="dashboard-group-controls" aria-label="Company group controls">
                <button type="button" onClick={expandVisibleGroups}>Expand all</button>
                <button type="button" onClick={collapseVisibleGroups}>Collapse all</button>
              </div>
            </div>
          </div>

          <div className="dashboard-table-wrap" aria-busy={initialLoading}>
            <table className="dashboard-filings-table">
              <thead>
                <tr>
                  <th>File / Client</th>
                  <th>Plan / EIN</th>
                  <th>Status</th>
                  <th>Coverage</th>
                  <th>Decisions needed</th>
                  <th>Uploaded</th>
                  <th>Action</th>
                  <th className="more-col" />
                </tr>
              </thead>
              <tbody>
                {initialLoading
                  ? Array.from({ length: 6 }, (_, index) => <DashboardSkeletonRow key={index} />)
                  : visibleGroups.flatMap((group) => {
                    const expanded = expandedGroupKeys.has(group.key);
                    return [
                      <DashboardCompanyRow
                        expanded={expanded}
                        group={group}
                        key={`company-${group.key}`}
                        onToggle={() => toggleCompanyGroup(group.key)}
                      />,
                      ...(expanded && companyErrors[group.key] ? [<tr key={`error-${group.key}`}><td colSpan={8}>{companyErrors[group.key]} <button onClick={() => setRetry((value) => value + 1)}>Retry</button></td></tr>] : []),
                      ...(expanded && !group.filings.length && companyLoading ? [<tr key={`loading-${group.key}`}><td colSpan={8}><InlineLoader label="Loading company filings" /></td></tr>] : []),
                      ...(expanded
                        ? group.filings.map((filing) => (
                          <DashboardFilingRow
                            filing={filing}
                            key={filing.id}
                            nested
                            onDeleteRequest={setDeleteTarget}
                          />
                        ))
                        : []),
                    ];
                  })}
              </tbody>
            </table>
          </div>

          {!initialLoading && !visibleGroups.length ? (
            <div className="empty-state"><FileText size={18} /> No filings match this view.</div>
          ) : null}

          <div className="dashboard-table-footer">
            <span>{initialLoading ? <InlineLoader label="Loading filings" /> : <>Showing {totalCompanies ? pageStartIndex + 1 : 0}-{pageEndIndex} of {totalCompanies} compan{totalCompanies === 1 ? "y" : "ies"} · {totalFilings} filing{totalFilings === 1 ? "" : "s"}</>}</span>
            <div>
              <button
                className="button secondary"
                disabled={currentPage === 1}
                onClick={() => setCurrentPage((page) => Math.max(1, page - 1))}
              >
                Prev
              </button>
              {paginationItems(currentPage, totalPages).map((item, index) =>
                item === "..." ? (
                  <span key={`ellipsis-${index}`} className="page-pill">...</span>
                ) : (
                  <button
                    key={item}
                    className={`pagination-page ${item === currentPage ? "active" : ""}`}
                    onClick={() => setCurrentPage(item)}
                    type="button"
                  >
                    {item}
                  </button>
                ),
              )}
              <button
                className="button secondary"
                disabled={currentPage === totalPages}
                onClick={() => setCurrentPage((page) => Math.min(totalPages, page + 1))}
              >
                Next
              </button>
            </div>
          </div>
        </section>
      </div>
    </div>
  );
}

function DashboardToastMessage({ onClose, toast }: { onClose: () => void; toast: NonNullable<DashboardToast> }) {
  const Icon = toast.tone === "success" ? CheckCircle2 : AlertTriangle;
  return (
    <div className={`review-toast toast-${toast.tone}`} role="status" aria-live="polite">
      <Icon size={20} />
      <div>
        <strong>{toast.title}</strong>
        <small>{toast.message}</small>
      </div>
      <button type="button" onClick={onClose} aria-label="Dismiss notification">
        <X size={14} />
      </button>
    </div>
  );
}

function DeleteFilingModal({
  error,
  filing,
  isDeleting,
  onCancel,
  onConfirm,
}: {
  error: string;
  filing: Filing;
  isDeleting: boolean;
  onCancel: () => void;
  onConfirm: () => void;
}) {
  const dialogRef = useRef<HTMLElement | null>(null);
  useDialogFocus(true, dialogRef, onCancel);
  return (
    <div className="dashboard-delete-backdrop" role="presentation" onMouseDown={onCancel}>
      <section
        ref={dialogRef}
        tabIndex={-1}
        aria-labelledby="delete-filing-title"
        aria-modal="true"
        className="dashboard-delete-modal"
        role="dialog"
        onMouseDown={(event) => event.stopPropagation()}
      >
        <div className="dashboard-delete-modal-head">
          <span className="dashboard-delete-icon"><Trash2 size={22} /></span>
          <div>
            <p>Remove from ERISAPros</p>
            <h2 id="delete-filing-title">Delete filing from dashboard?</h2>
          </div>
        </div>
        <p className="dashboard-delete-copy">
          This removes the filing from the ERISAPros dashboard and review queue only. The ShareFile document and source folder will remain unchanged.
        </p>
        <div className="dashboard-delete-summary">
          <span>
            <small>Filing</small>
            <strong>{formatFilingDisplayName(filing.file_name)}</strong>
          </span>
          <span>
            <small>Client</small>
            <strong>{filingClientName(filing)}</strong>
          </span>
          <span>
            <small>Plan / EIN</small>
            <strong>{filingPlanIdentity(filing)}</strong>
          </span>
        </div>
        {error ? <div className="dashboard-delete-error">{error}</div> : null}
        <div className="dashboard-delete-actions">
          <button className="button secondary" type="button" disabled={isDeleting} onClick={onCancel}>
            Cancel
          </button>
          <button className="button dashboard-delete-confirm" type="button" disabled={isDeleting} onClick={onConfirm}>
            {isDeleting ? <InlineLoader label="Deleting filing" /> : <><Trash2 size={17} /> Delete from dashboard</>}
          </button>
        </div>
      </section>
    </div>
  );
}

function DashboardKpi({
  icon,
  value,
  label,
  tone,
  featured,
  note,
  loading = false,
}: {
  icon: ReactNode;
  value: number;
  label: string;
  tone: "ready" | "warn" | "danger" | "info";
  featured?: boolean;
  note?: string;
  loading?: boolean;
}) {
  return (
    <div className={`dashboard-kpi card dashboard-kpi-${tone} ${featured ? "featured" : ""}`}>
      <span>{icon}</span>
      <div>
        <small>{label}</small>
        {loading ? <Skeleton className="skeleton-kpi-value" /> : <strong>{value}</strong>}
        {loading ? <Skeleton className="skeleton-kpi-note" /> : note ? <em>{note}</em> : null}
      </div>
      <i />
    </div>
  );
}

function DashboardSkeletonRow() {
  return (
    <tr className="dashboard-skeleton-row">
      <td><div className="dashboard-skeleton-file"><Skeleton className="skeleton-icon" /><span><Skeleton className="skeleton-line skeleton-line-wide" /><Skeleton className="skeleton-line skeleton-line-short" /></span></div></td>
      <td><Skeleton className="skeleton-line skeleton-line-medium" /><Skeleton className="skeleton-line skeleton-line-short" /></td>
      <td><Skeleton className="skeleton-pill" /><Skeleton className="skeleton-line skeleton-line-short" /></td>
      <td><Skeleton className="skeleton-line skeleton-line-medium" /><Skeleton className="skeleton-progress" /></td>
      <td><Skeleton className="skeleton-line skeleton-line-short" /><Skeleton className="skeleton-line skeleton-line-short" /></td>
      <td><Skeleton className="skeleton-line skeleton-line-short" /></td>
      <td><Skeleton className="skeleton-button" /></td>
      <td><Skeleton className="skeleton-icon-small" /></td>
    </tr>
  );
}

function FilterDropdown({
  compact,
  icon,
  label,
  onChange,
  options,
  value,
}: {
  compact?: boolean;
  icon?: ReactNode;
  label: string;
  onChange: (value: string) => void;
  options: Array<{ value: string; label: string }>;
  value: string;
}) {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLDivElement | null>(null);
  const selected = options.find((option) => option.value === value) || options[0];

  useEffect(() => {
    function onPointerDown(event: PointerEvent) {
      if (!ref.current?.contains(event.target as Node)) setOpen(false);
    }
    document.addEventListener("pointerdown", onPointerDown);
    return () => document.removeEventListener("pointerdown", onPointerDown);
  }, []);

  return (
    <div className={`filter-dropdown ${compact ? "compact" : ""}`} ref={ref}>
      <button className="filter-dropdown-trigger" type="button" onClick={() => setOpen((current) => !current)} aria-expanded={open}>
        {icon ? <span className="filter-dropdown-icon">{icon}</span> : null}
        <span className="filter-dropdown-label">{label}</span>
        <strong>{selected.label}</strong>
        <ChevronDown size={16} />
      </button>
      {open ? (
        <div className="filter-dropdown-menu">
          {options.map((option) => (
            <button
              className={option.value === value ? "selected" : ""}
              key={option.value}
              type="button"
              onClick={() => {
                onChange(option.value);
                setOpen(false);
              }}
            >
              <span>{option.label}</span>
              {option.value === value ? <Check size={16} /> : null}
            </button>
          ))}
        </div>
      ) : null}
    </div>
  );
}

function DashboardCompanyRow({
  expanded,
  group,
  onToggle,
}: {
  expanded: boolean;
  group: DashboardCompanyGroup;
  onToggle: () => void;
}) {
  const summary = dashboardCompanySummary(group);
  const coverage = dashboardCompanyCoverage(group);
  const decisions = group.summary?.decisions ?? group.filings.reduce((total, filing) => total + filingDecisionCount(filing), 0);
  const blocked = group.summary?.blocked ?? group.filings.reduce((total, filing) => total + (filing.blocked_field_count || 0), 0);
  const filingCount = group.summary?.filing_count ?? group.filings.length;
  const latestFiling = group.filings[0];
  const latestDate = group.summary?.latest_created_at || latestFiling.created_at;
  const planIdentities = new Set(group.summary?.plans ?? group.filings.map(filingPlanIdentity).filter((value) => value !== "Plan pending"));
  return (
    <tr className={`dashboard-company-row dashboard-company-${summary.tone}`}>
      <td>
        <button
          aria-expanded={expanded}
          aria-label={`${expanded ? "Collapse" : "Expand"} ${group.name} filings`}
          className="dashboard-company-toggle"
          onClick={onToggle}
          type="button"
        >
          <span className="dashboard-company-chevron">
            {expanded ? <ChevronDown size={17} /> : <ChevronRight size={17} />}
          </span>
          <span className="dashboard-company-icon"><Building2 size={20} /></span>
          <span>
            <strong>{group.name}</strong>
            <small>{filingCount} Schedule A filing{filingCount === 1 ? "" : "s"}</small>
          </span>
        </button>
      </td>
      <td>
        <div className="dashboard-company-plan-summary">
          <strong>{planIdentities.size || filingCount} plan{(planIdentities.size || filingCount) === 1 ? "" : "s"}</strong>
          <small>{planIdentities.size === 1 ? [...planIdentities][0] : "Multiple plans / contracts"}</small>
        </div>
      </td>
      <td>
        <div className="dashboard-company-status-summary">
          <span className={`dashboard-company-status ${summary.tone}`}>{summary.label}</span>
          <small>{summary.detail}</small>
        </div>
      </td>
      <td>
        <div className={`dashboard-confidence ${coverage.pending ? "pending" : ""}`}>
          <strong>{coverage.headline}</strong>
          <small>{coverage.detail}</small>
          <div className="confidence-track">
            <i className={coverage.barClass} style={{ width: coverage.width }} />
          </div>
        </div>
      </td>
      <td>
        <div className="dashboard-issues">
          <strong>{decisions} decision{decisions === 1 ? "" : "s"}</strong>
          <small><i className="issue-dot high" /> {decisions} review item{decisions === 1 ? "" : "s"}</small>
          <small><i className="issue-dot medium" /> {blocked} blocked</small>
        </div>
      </td>
      <td>
        <div className="dashboard-uploaded-on">
          <span>{shortDate(latestDate)}</span>
          <small>Latest {shortTime(latestDate)}</small>
        </div>
      </td>
      <td>
        <button className="button dashboard-company-open-button" onClick={onToggle} type="button">
          {expanded ? "Close" : "Open"} <span aria-hidden="true">({filingCount})</span>
        </button>
      </td>
      <td className="more-col" />
    </tr>
  );
}

function DashboardFilingRow({
  filing,
  nested = false,
  onDeleteRequest,
}: {
  filing: Filing;
  nested?: boolean;
  onDeleteRequest: (filing: Filing) => void;
}) {
  const missingOther = (filing.missing_medium_priority_count || 0) + (filing.missing_low_priority_count || 0);
  const decisionCount = filingDecisionCount(filing);
  const totalFields = filing.review_field_count || DASHBOARD_REVIEW_FIELD_TOTAL;
  const missingFields = (filing.missing_high_priority_count || 0) + missingOther;
  const foundFields = filing.review_field_count ? (filing.found_field_count || 0) : Math.max(0, totalFields - missingFields);
  const pipelineStage = dashboardPipelineStage(filing);
  const fieldMetrics = dashboardFieldMetrics(filing, foundFields, totalFields, pipelineStage);
  const issueMetrics = dashboardIssueMetrics(filing, decisionCount, pipelineStage);
  const displayName = formatFilingDisplayName(filing.file_name);
  const clientName = filingClientName(filing);
  const planIdentity = filingPlanIdentity(filing);
  const planName = filingPlanName(filing, pipelineStage);
  const automation = dashboardAutomationState(filing);
  const updateMode = dashboardUpdateMode(filing);
  const readyAction = automation
    ? automation.status === "COMPLETED"
    : filing.status === "APPROVED" || filing.status === "READY_FOR_APPROVAL";
  const statusDotTone = automation
    ? automation.tone
    : filing.status === "FAILED" || filing.status === "REJECTED"
    ? "danger"
    : filing.status === "APPROVED"
      ? "ready"
      : pipelineStage.tone === "warn"
        ? "warn"
        : "info";

  return (
    <tr className={nested ? "dashboard-filing-child-row" : undefined} id={nested ? `dashboard-filing-${filing.id}` : undefined}>
      <td>
        <Link className="dashboard-filing-cell" to={`/filings/${filing.id}`}>
          <i className={`dashboard-status-dot ${statusDotTone}`} />
          <FileText size={22} />
          <span>
            <strong>{displayName}</strong>
            <small>{nested ? `Schedule A · ${clientName}` : clientName}</small>
          </span>
        </Link>
      </td>
      <td>
        <div className="dashboard-plan-cell">
          <strong>{planIdentity}</strong>
          <small>{planName}</small>
        </div>
      </td>
      <td>
        <div className="dashboard-stage-cell">
          {automation ? (
            <span className={`badge automation-status ${automation.badgeClass}`}>{automation.label}</span>
          ) : (
            <StatusBadge status={filing.status} />
          )}
          <span className={`badge dashboard-update-mode ${updateMode.badgeClass}`}>{updateMode.label}</span>
          <ScheduleAContractBadge type={filing.schedule_a_contract_type || "UNKNOWN"} compact />
          <small>{automation?.detail || pipelineStage.detail}</small>
        </div>
      </td>
      <td>
        <div className={`dashboard-confidence ${fieldMetrics.pending ? "pending" : ""}`}>
          <strong>{fieldMetrics.headline}</strong>
          <small>{fieldMetrics.detail}</small>
          <div className="confidence-track">
            <i className={fieldMetrics.barClass} style={{ width: fieldMetrics.width }} />
          </div>
        </div>
      </td>
      <td>
        <div className="dashboard-issues">
          <strong>{issueMetrics.headline}</strong>
          <small><i className="issue-dot high" /> {issueMetrics.highDetail}</small>
          <small><i className="issue-dot medium" /> {issueMetrics.otherDetail}</small>
        </div>
      </td>
      <td>
        <div className="dashboard-uploaded-on">
          <span>{shortDate(filing.created_at)}</span>
          <small>{shortTime(filing.created_at)}</small>
          {filing.processing_summary?.last_processed_at ? <small>Processed {shortDate(filing.processing_summary.last_processed_at)}</small> : null}
          {filing.processing_summary?.last_duplicate_detected_at ? <small>Duplicate received · existing record reused</small> : null}
        </div>
      </td>
      <td>
        <div className="dashboard-row-actions">
          <Link className="button dashboard-review-button" to={`/filings/${filing.id}`} aria-label={`Review ${displayName}`}>
            {automation?.actionLabel || (readyAction ? "View" : "Review")} <Eye size={16} />
          </Link>
        </div>
      </td>
      <td className="more-col">
        <button
          className="dashboard-delete-row-button"
          type="button"
          aria-label={`Delete ${displayName} from dashboard`}
          title="Delete from dashboard"
          onClick={() => onDeleteRequest(filing)}
        >
          <Trash2 size={17} />
        </button>
      </td>
    </tr>
  );
}

type AutomationPresentation = {
  actionLabel: string;
  badgeClass: "info" | "warn" | "ready" | "fail";
  detail: string;
  label: "Processing" | "Action Needed" | "Completed" | "Failed";
  status: FTWAutomationStatus;
  tone: "info" | "warn" | "ready" | "danger";
};

type DashboardUpdateMode = {
  badgeClass: "info" | "ready" | "warn";
  label: "Automatic update" | "Automatically updated" | "Automatically verified" | "Automatically completed" | "Manual update" | "Manual update required";
};

function dashboardUpdateMode(filing: Filing): DashboardUpdateMode {
  if (["QUEUED", "SENT_TO_GROUNDX", "EXTRACTING", "RAW_EXTRACTION_SAVED", "MAPPING"].includes(filing.processing_summary?.extraction_status || "")) {
    return { label: "Automatic update", badgeClass: "info" };
  }
  const automationStatus = filing.automation_status;
  if (automationStatus === "COMPLETED") {
    if (filing.verified_receipt_id && filing.verified_update_at && filing.verified_update_action) {
      return { label: "Automatically updated", badgeClass: "ready" };
    }
    if (filing.verified_update_count === 0 && filing.verified_update_at && filing.verified_update_action === "NO_CHANGE") {
      return { label: "Automatically verified", badgeClass: "ready" };
    }
    return { label: "Automatically completed", badgeClass: "ready" };
  }
  if (automationStatus === "ACTION_NEEDED" || automationStatus === "FAILED") {
    return { label: "Manual update required", badgeClass: "warn" };
  }
  if (automationIsActive(automationStatus)) {
    return { label: "Automatic update", badgeClass: "info" };
  }
  return { label: "Manual update", badgeClass: "warn" };
}

function dashboardAutomationState(filing: Filing): AutomationPresentation | null {
  if (["QUEUED", "SENT_TO_GROUNDX", "EXTRACTING", "RAW_EXTRACTION_SAVED", "MAPPING"].includes(filing.processing_summary?.extraction_status || "")) {
    return { status: "PROCESSING", label: "Processing", detail: filing.processing_summary?.is_reprocessing ? "Reprocessing the stored Schedule A." : "Extraction is in progress.", actionLabel: "View progress", badgeClass: "info", tone: "info" };
  }
  const status = filing.automation_status;
  if (!status || status === "DISABLED") return null;
  if (status === "COMPLETED") {
    const updatedFields = filing.verified_update_count;
    const verifiedWrite = Boolean(filing.verified_receipt_id && filing.verified_update_at && filing.verified_update_action);
    const verifiedNoop = updatedFields === 0 && filing.verified_update_at && filing.verified_update_action === "NO_CHANGE";
    const detail = verifiedWrite
      ? ((updatedFields || 0) > 0
        ? `${updatedFields} FT Williams field${updatedFields === 1 ? "" : "s"} updated and read-back verified.`
        : "FT Williams update read-back verified. Open the receipt for details.")
      : verifiedNoop ? "No FT Williams changes were needed; current values already match."
      : "Workflow completed. Open the detailed review for verified update evidence.";
    return { status, label: "Completed", detail, actionLabel: "View result", badgeClass: "ready", tone: "ready" };
  }
  const detail = filing.automation_reasons?.[0] || "The automated FT Williams workflow is evaluating this filing.";
  if (status === "ACTION_NEEDED") {
    return { status, label: "Action Needed", detail, actionLabel: "Resolve issue", badgeClass: "warn", tone: "warn" };
  }
  if (status === "FAILED") {
    return { status, label: "Failed", detail, actionLabel: "View issue", badgeClass: "fail", tone: "danger" };
  }
  return { status, label: "Processing", detail, actionLabel: "View progress", badgeClass: "info", tone: "info" };
}

function automationPriority(status?: FTWAutomationStatus) {
  if (status === "ACTION_NEEDED") return 0;
  if (status === "PROCESSING" || status === "BRING_FORWARD_REQUIRED" || status === "SAFE_TO_SEND") return 1;
  if (status === "FAILED") return 2;
  if (status === "COMPLETED") return 3;
  return 2;
}

function automationIsActive(status?: FTWAutomationStatus) {
  return status === "PROCESSING" || status === "BRING_FORWARD_REQUIRED" || status === "SAFE_TO_SEND";
}

function compareDashboardFilings(a: Filing, b: Filing) {
  const priorityDifference = automationPriority(a.automation_status) - automationPriority(b.automation_status);
  return priorityDifference || new Date(b.created_at).getTime() - new Date(a.created_at).getTime();
}

function ScheduleAContractBadge({ type, compact = false }: { type: ScheduleAContractType; compact?: boolean }) {
  const tone = type === "EXPERIENCE_RATED"
    ? "experience"
    : type === "NONEXPERIENCE_RATED"
      ? "nonexperience"
      : type === "NEEDS_REVIEW"
        ? "review"
        : "unknown";
  return <span className={`contract-type-badge ${tone} ${compact ? "compact" : ""}`}>{contractTypeLabel(type)}</span>;
}

function contractTypeLabel(type: ScheduleAContractType) {
  if (type === "EXPERIENCE_RATED") return "Experience rated";
  if (type === "NONEXPERIENCE_RATED") return "Nonexperience rated";
  if (type === "NEEDS_REVIEW") return "Needs type review";
  return "Type unknown";
}

function filingClientName(filing: Filing) {
  if (filing.dashboard_client_name?.trim()) return filing.dashboard_client_name.trim();
  const clientName = firstStringFromPackageDocuments(filing, ["client_name", "client"]);
  return clientName || xmlValue(filing.proposed_xml, "SponsorName") || "Client pending";
}

function filingPlanIdentity(filing: Filing) {
  const ein = filing.dashboard_ein || firstXmlValue(filing.proposed_xml, ["EIN", "EmployerEIN", "SponsorEIN", "SponsEIN", "SponsDfeEIN"]);
  const planNumber = filing.dashboard_plan_number || firstXmlValue(filing.proposed_xml, ["PlanNum", "PN", "PlanNumber", "SponsDfePlanNum"]);
  if (ein && planNumber) return `${ein} / ${planNumber}`;
  if (ein) return ein;
  const docEin = firstStringFromPackageDocuments(filing, ["ein", "company_employer_id", "customer_id"]);
  const docPlanNumber = firstStringFromPackageDocuments(filing, ["plan_number", "plan_num", "pn"]);
  if (docEin && docPlanNumber) return `${docEin} / ${docPlanNumber}`;
  if (isWaitingForFiles(filing.status)) return "Waiting for package";
  if (isProcessingStatus(filing.status)) return "Plan details loading";
  return "Plan pending";
}

function filingPlanName(filing: Filing, stage: DashboardPipelineStage) {
  const name = filing.dashboard_plan_name || firstXmlValue(filing.proposed_xml, ["PlanName", "PlanNm"]) || firstStringFromPackageDocuments(filing, ["plan_name"]);
  if (name) return name;
  if (isWaitingForFiles(filing.status)) return stage.detail;
  if (isProcessingStatus(filing.status)) return "Plan details will appear after extraction";
  return "Plan details pending";
}

type DashboardPipelineStage = {
  detail: string;
  pendingMetrics: boolean;
  tone: "info" | "warn" | "ready" | "danger";
};

function dashboardPipelineStage(filing: Filing): DashboardPipelineStage {
  if (filing.status === "WAITING_FOR_WORKSHEET") {
    return {
      detail: "Schedule A received. Waiting for the matching Plan Worksheet.",
      pendingMetrics: true,
      tone: "warn",
    };
  }
  if (filing.status === "WAITING_FOR_SCHEDULE_A") {
    return {
      detail: "Plan Worksheet received. Waiting for the matching Schedule A PDF.",
      pendingMetrics: true,
      tone: "warn",
    };
  }
  if (filing.status === "UPLOADED" || filing.status === "QUEUED") {
    return {
      detail: "Schedule A received. Extraction is queued.",
      pendingMetrics: true,
      tone: "info",
    };
  }
  if (filing.status === "EXTRACTING") {
    return {
      detail: "Extracting with EyeLevel, then mapping fields.",
      pendingMetrics: true,
      tone: "info",
    };
  }
  if (filing.status === "EXTRACTED" || filing.status === "MAPPED") {
    return {
      detail: "Mapping complete. Loading FT Williams current values.",
      pendingMetrics: true,
      tone: "info",
    };
  }
  if (filing.status === "QUERYING_FTW_CURRENT") {
    return {
      detail: "Fetching current Form 5500 and Schedule A values from FT Williams.",
      pendingMetrics: true,
      tone: "info",
    };
  }
  if (filing.status === "NEEDS_REVIEW") {
    return {
      detail: "FTW current values loaded. Review field decisions.",
      pendingMetrics: false,
      tone: "warn",
    };
  }
  if (filing.status === "READY_FOR_APPROVAL") {
    return {
      detail: "Fields reviewed. Select changes to send to FT Williams.",
      pendingMetrics: false,
      tone: "ready",
    };
  }
  if (filing.status === "APPROVED") {
    return {
      detail: "Ready to select changes for FT Williams.",
      pendingMetrics: false,
      tone: "ready",
    };
  }
  if (filing.status === "FAILED" || filing.status === "REJECTED") {
    return {
      detail: dashboardFailureDetail(filing.error_message),
      pendingMetrics: false,
      tone: "danger",
    };
  }
  return {
    detail: "Package is being prepared for review.",
    pendingMetrics: false,
    tone: "info",
  };
}

function dashboardFailureDetail(errorMessage?: string | null) {
  const normalized = String(errorMessage || "").trim().toLowerCase();
  if (!normalized) return "Needs review before continuing.";
  if (normalized.includes("locked") || normalized.includes("not currently editable")) {
    return "FT Williams filing is locked. Unlock or amend it, then refresh.";
  }
  if (normalized.includes("bring forward") || normalized.includes("current-year")) {
    return "Current-year FT Williams data is missing. Complete Bring Forward, then refresh.";
  }
  if (
    normalized.includes("ft williams")
    || normalized.includes("ftwlink")
    || normalized.includes("xml")
    || normalized.includes("tag")
    || normalized.includes("dolschedule")
    || normalized.includes("dol5500")
  ) {
    return "FT Williams needs attention. Open the filing to review the affected field.";
  }
  return "Processing needs attention. Open the filing for details.";
}

function dashboardFieldMetrics(
  filing: Filing,
  foundFields: number,
  totalFields: number,
  stage: DashboardPipelineStage,
) {
  if (stage.pendingMetrics) {
    const queued = filing.status === "UPLOADED" || filing.status === "QUEUED";
    const queryingFtw = filing.status === "EXTRACTED" || filing.status === "MAPPED" || filing.status === "QUERYING_FTW_CURRENT";
    const width = queryingFtw ? "72%" : filing.status === "EXTRACTING" ? "46%" : queued ? "22%" : "0%";
    return {
      headline: isWaitingForFiles(filing.status)
        ? "Waiting for files"
        : queryingFtw
          ? "Fetching FTW current data"
          : filing.status === "EXTRACTING"
            ? "Extraction in progress"
            : "Queued",
      detail: isWaitingForFiles(filing.status)
        ? "Coverage starts after both files arrive"
        : queryingFtw
          ? "Comparison starts after FTW values load"
          : "Field coverage pending",
      pending: true,
      barClass: queryingFtw || filing.status === "EXTRACTING" ? "confidence-low" : "confidence-missing",
      width,
    };
  }

  const coverage = foundFields / totalFields;
  return {
    headline: `${foundFields} of ${totalFields} fields`,
    detail: `${percent(coverage)} complete`,
    pending: false,
    barClass: coverage >= 0.8 ? "confidence-medium" : coverage > 0 ? "confidence-low" : "confidence-missing",
    width: percent(coverage),
  };
}

function dashboardIssueMetrics(
  filing: Filing,
  decisionCount: number,
  stage: DashboardPipelineStage,
) {
  if (stage.pendingMetrics) {
    return {
      headline: "Pending",
      highDetail: "Review items not calculated yet",
      otherDetail: "Blocked fields pending",
    };
  }

  return {
    headline: `${decisionCount} decision${decisionCount === 1 ? "" : "s"}`,
    highDetail: `${decisionCount} review item${decisionCount === 1 ? "" : "s"}`,
    otherDetail: `${filing.blocked_field_count || 0} blocked`,
  };
}

function isWaitingForFiles(status: Filing["status"]) {
  return status === "WAITING_FOR_WORKSHEET" || status === "WAITING_FOR_SCHEDULE_A";
}

function dashboardChangeToast(previous: Filing[] | null, next: Filing[]): DashboardToast {
  if (!previous) return null;
  const previousById = new Map(previous.map((filing) => [filing.id, filing]));
  const newFilings = next.filter((filing) => !previousById.has(filing.id));
  const changedFilings = next.filter((filing) => {
    const old = previousById.get(filing.id);
    return old ? filingChangeSignature(old) !== filingChangeSignature(filing) : false;
  });
  const events = [...newFilings, ...changedFilings];
  if (!events.length) return null;
  if (events.length > 1) {
    return {
      tone: events.some((filing) => filing.status === "FAILED" || filing.status === "REJECTED") ? "error" : "success",
      title: "ShareFile activity updated",
      message: `${events.length} filing${events.length === 1 ? "" : "s"} updated from ShareFile.`,
    };
  }
  const filing = events[0];
  const displayName = formatFilingDisplayName(filing.file_name);
  const old = previousById.get(filing.id);
  if (!old) return filingStatusToast(filing, displayName);
  if (old.status !== filing.status) return filingStatusToast(filing, displayName);
  return {
    tone: "success",
    title: "Filing package updated",
    message: `${displayName} was updated from ShareFile.`,
  };
}

function filingChangeSignature(filing: Filing) {
  return [
    filing.status,
    filing.updated_at,
    filing.package_document_count,
    filing.missing_high_priority_count,
    filing.missing_medium_priority_count,
    filing.missing_low_priority_count,
    filing.low_confidence_count,
    filing.unmapped_count,
  ].join("|");
}

function filingStatusToast(filing: Filing, displayName: string): NonNullable<DashboardToast> {
  if (filing.status === "WAITING_FOR_WORKSHEET") {
    return {
      tone: "success",
      title: "Schedule A received",
      message: `${displayName} is waiting for the matching Plan Worksheet.`,
    };
  }
  if (filing.status === "WAITING_FOR_SCHEDULE_A") {
    return {
      tone: "success",
      title: "Plan Worksheet received",
      message: "Waiting for the matching Schedule A PDF.",
    };
  }
  if (filing.status === "QUEUED" || filing.status === "UPLOADED") {
    return {
      tone: "success",
      title: "Filing package ready",
      message: `${displayName} has both files and extraction is queued.`,
    };
  }
  if (filing.status === "EXTRACTING") {
    return {
      tone: "success",
      title: "Extraction started",
      message: `${displayName} is being extracted and mapped.`,
    };
  }
  if (filing.status === "QUERYING_FTW_CURRENT" || filing.status === "EXTRACTED" || filing.status === "MAPPED") {
    return {
      tone: "success",
      title: "Loading FT Williams current data",
      message: `${displayName} is loading current Form 5500 and Schedule A values.`,
    };
  }
  if (filing.status === "NEEDS_REVIEW" || filing.status === "READY_FOR_APPROVAL") {
    return {
      tone: "success",
      title: "Filing ready for review",
      message: `${displayName} is ready for field review.`,
    };
  }
  if (filing.status === "FAILED" || filing.status === "REJECTED") {
    return {
      tone: "error",
      title: "Filing needs attention",
      message: `${displayName} needs review before it can continue.`,
    };
  }
  return {
    tone: "success",
    title: "Filing updated",
    message: `${displayName} was updated from ShareFile.`,
  };
}

function readExpandedCompanyGroups() {
  if (typeof window === "undefined") return new Set<string>();
  try {
    const stored = JSON.parse(window.sessionStorage.getItem(DASHBOARD_EXPANDED_GROUPS_KEY) || "[]");
    return new Set<string>(Array.isArray(stored) ? stored.filter((value) => typeof value === "string") : []);
  } catch {
    return new Set<string>();
  }
}

function groupFilingsByCompany(filings: Filing[]): DashboardCompanyGroup[] {
  const groups = new Map<string, Filing[]>();
  for (const filing of filings) {
    const key = filingCompanyGroupKey(filing);
    const current = groups.get(key) || [];
    current.push(filing);
    groups.set(key, current);
  }

  return [...groups.entries()]
    .map(([key, companyFilings]) => {
      const sorted = [...companyFilings].sort(compareDashboardFilings);
      const namedFiling = sorted.find((filing) => filingClientName(filing) !== "Client pending") || sorted[0];
      return {
        key,
        name: filingClientName(namedFiling),
        filings: sorted,
      };
    })
    .sort((a, b) => {
      const priorityDifference = automationPriority(a.filings[0].automation_status) - automationPriority(b.filings[0].automation_status);
      return priorityDifference || new Date(b.filings[0].created_at).getTime() - new Date(a.filings[0].created_at).getTime();
    });
}

function filingCompanyGroupKey(filing: Filing) {
  const canonicalClient = filing.dashboard_client_group_key?.trim();
  if (canonicalClient) return canonicalClient;
  const ein = filing.dashboard_ein || firstXmlValue(filing.proposed_xml, ["EIN", "EmployerEIN", "SponsorEIN", "SponsEIN", "SponsDfeEIN"])
    || firstStringFromPackageDocuments(filing, ["ein", "company_employer_id"]);
  const normalizedEin = ein.replace(/\D/g, "");
  const clientName = filingClientName(filing);
  const normalizedName = clientName
    .toLowerCase()
    .replace(/&/g, " and ")
    .replace(/[^a-z0-9]+/g, " ")
    .trim()
    .replace(/\s+/g, "-");
  // Legacy/manual filings without canonical ShareFile metadata retain their
  // name-first fallback; missing/stale EINs must not split one named client.
  if (normalizedName && clientName !== "Client pending") return `name-${normalizedName}`;
  if (normalizedEin) return `ein-${normalizedEin}`;
  return `filing-${filing.id}`;
}

function dashboardCompanySummary(group: DashboardCompanyGroup) {
  if (group.summary) {
    const s = group.summary;
    if (s.completed === s.filing_count) return { label: "Completed", detail: "All filings completed", tone: "ready" as const };
    if (s.failed) return { label: "Needs attention", detail: `${s.failed} filing${s.failed === 1 ? "" : "s"} failed`, tone: "danger" as const };
    if (s.needs_review) return { label: "Needs review", detail: `${s.needs_review} filing${s.needs_review === 1 ? " requires" : "s require"} decisions`, tone: "warn" as const };
    if (s.processing) return { label: "Processing", detail: `${s.processing} filing${s.processing === 1 ? "" : "s"} in progress`, tone: "info" as const };
    if (s.ready === s.filing_count) return { label: "Ready", detail: "All filings reviewed", tone: "ready" as const };
    return { label: "In progress", detail: `${s.ready} of ${s.filing_count} ready`, tone: "info" as const };
  }
  const completed = group.filings.filter((filing) => filing.automation_status === "COMPLETED").length;
  const activeFilings = group.filings.filter((filing) => filing.automation_status !== "COMPLETED");
  const failed = activeFilings.filter((filing) => filing.status === "FAILED" || filing.status === "REJECTED").length;
  const needsReview = activeFilings.filter((filing) => filing.status === "NEEDS_REVIEW").length;
  const ready = activeFilings.filter((filing) => filing.status === "APPROVED" || filing.status === "READY_FOR_APPROVAL").length;
  const processing = activeFilings.filter((filing) => isProcessingStatus(filing.status)).length;

  if (completed === group.filings.length) return { label: "Completed", detail: "All filings completed", tone: "ready" as const };
  if (failed) return { label: "Needs attention", detail: `${failed} filing${failed === 1 ? "" : "s"} failed`, tone: "danger" as const };
  if (needsReview) return { label: "Needs review", detail: `${needsReview} filing${needsReview === 1 ? " requires" : "s require"} decisions`, tone: "warn" as const };
  if (processing) return { label: "Processing", detail: `${processing} filing${processing === 1 ? "" : "s"} in progress`, tone: "info" as const };
  if (ready === group.filings.length) return { label: "Ready", detail: "All filings reviewed", tone: "ready" as const };
  return { label: "In progress", detail: `${ready} of ${group.filings.length} ready`, tone: "info" as const };
}

function dashboardCompanyCoverage(group: DashboardCompanyGroup) {
  if (group.summary) {
    const s = group.summary;
    if (!s.measured) return { headline: "Coverage pending", detail: "Available after extraction", pending: true, barClass: "confidence-missing", width: "0%" };
    const completion = s.field_total ? s.found / s.field_total : 0;
    return { headline: `${s.found} of ${s.field_total} fields`, detail: `${percent(completion)} complete · ${s.measured}/${s.filing_count} measured`,
      pending: false, barClass: completion >= 0.8 ? "confidence-medium" : completion > 0 ? "confidence-low" : "confidence-missing", width: percent(completion) };
  }
  const measuredFilings = group.filings.filter((filing) => !dashboardPipelineStage(filing).pendingMetrics);
  if (!measuredFilings.length) {
    return {
      headline: "Coverage pending",
      detail: "Available after extraction",
      pending: true,
      barClass: "confidence-missing",
      width: "0%",
    };
  }

  const totals = measuredFilings.reduce((aggregate, filing) => {
    const total = filing.review_field_count || DASHBOARD_REVIEW_FIELD_TOTAL;
    const missing = (filing.missing_high_priority_count || 0)
      + (filing.missing_medium_priority_count || 0)
      + (filing.missing_low_priority_count || 0);
    const found = filing.review_field_count ? (filing.found_field_count || 0) : Math.max(0, total - missing);
    return { found: aggregate.found + found, total: aggregate.total + total };
  }, { found: 0, total: 0 });
  const completion = totals.total ? totals.found / totals.total : 0;

  return {
    headline: `${totals.found} of ${totals.total} fields`,
    detail: `${percent(completion)} complete · ${measuredFilings.length}/${group.filings.length} measured`,
    pending: false,
    barClass: completion >= 0.8 ? "confidence-medium" : completion > 0 ? "confidence-low" : "confidence-missing",
    width: percent(completion),
  };
}

function filingDecisionCount(filing: Filing) {
  return filing.decision_required_count || 0;
}

function firstStringFromPackageDocuments(filing: Filing, keys: string[]) {
  for (const document of filing.package_documents || []) {
    for (const key of keys) {
      const value = stringFromRecord(document, key);
      if (value) return value;
    }
  }
  return "";
}

function stringFromRecord(record: Record<string, unknown> | undefined, key: string) {
  const value = record?.[key];
  return typeof value === "string" && value.trim() ? value.trim() : "";
}

function firstXmlValue(xml: string | null | undefined, tags: string[]) {
  for (const tag of tags) {
    const value = xmlValue(xml, tag);
    if (value) return value;
  }
  return "";
}

function xmlValue(xml: string | null | undefined, tag: string) {
  if (!xml) return "";
  const match = xml.match(new RegExp(`<${tag}>([^<]*)</${tag}>`, "i"));
  return match?.[1]?.trim() || "";
}

function shortDate(value: string) {
  return new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric", year: "numeric" }).format(new Date(value));
}

function shortTime(value: string) {
  return new Intl.DateTimeFormat(undefined, { hour: "numeric", minute: "2-digit" }).format(new Date(value));
}

function matchesDateFilter(value: string, filter: DateFilter) {
  if (filter === "ALL") return true;
  const date = new Date(value);
  const now = new Date();
  if (Number.isNaN(date.getTime())) return false;

  const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  if (filter === "TODAY") {
    return date >= startOfToday;
  }

  const days = filter === "LAST_7" ? 7 : 30;
  const threshold = new Date(startOfToday);
  threshold.setDate(startOfToday.getDate() - (days - 1));
  return date >= threshold;
}

function isProcessingStatus(status: Filing["status"]) {
  return [
    "WAITING_FOR_WORKSHEET",
    "WAITING_FOR_SCHEDULE_A",
    "QUEUED",
    "UPLOADED",
    "EXTRACTING",
    "EXTRACTED",
    "MAPPED",
    "QUERYING_FTW_CURRENT",
  ].includes(status);
}

function paginationItems(currentPage: number, totalPages: number) {
  if (totalPages <= 7) return Array.from({ length: totalPages }, (_, index) => index + 1);
  const pages = new Set([1, totalPages, currentPage, currentPage - 1, currentPage + 1]);
  return [...pages]
    .filter((page) => page >= 1 && page <= totalPages)
    .sort((a, b) => a - b)
    .reduce<(number | "...")[]>((items, page) => {
      const previous = items[items.length - 1];
      if (typeof previous === "number" && page - previous > 1) items.push("...");
      items.push(page);
      return items;
    }, []);
}
