// SPDX-License-Identifier: Apache-2.0
// REST client. Every URL is resolved against the current document so the Home Assistant
// ingress base path (dynamic, unknown at build time) never matters. Never use `/api/...`.
import type {
  BatteryAdapterSuggestion,
  BatteryModelView,
  BatteryControlState,
  CheckResult,
  ConfigHistoryEntry,
  ConfigSectionName,
  ControlState,
  Decision,
  DecisionExplain,
  DecisionKind,
  DecisionPage,
  DeviceControlState,
  Diagnostics,
  EnergyPrefs,
  EntityCandidate,
  EvMode,
  EvState,
  EvTarget,
  FlexView,
  ForecastAccuracyView,
  GridEvents,
  GridStatus,
  HaEntitiesStatus,
  HistoryRestore,
  ImportResult,
  Info,
  Lab,
  LabSettings,
  ManualChargeRequest,
  NotificationTest,
  NotificationsConfig,
  NotificationsStatus,
  OperatingMode,
  OperationConfig,
  OverrideCommand,
  ParamValue,
  ParamsApplied,
  ParamsListing,
  PlanStatus,
  PlanView,
  PreviewResult,
  PriceReport,
  ProgramJob,
  PvForecastView,
  Reason,
  ReplanAck,
  RiskView,
  SiteConfig,
  TemplateDetail,
  TemplateKind,
  TemplateList,
  ValidationIssue,
  VerificationView,
} from './types';

export const API_PREFIX = 'api/v1/';

/** Resolve a path relative to the current document (works below any ingress prefix). */
export function apiUrl(path: string, base: string = location.href): URL {
  return new URL(path.replace(/^\/+/, ''), base);
}

/** URL of the live WebSocket (ws/wss follows the page scheme). */
export function liveUrl(base: string = location.href): string {
  const url = apiUrl(`${API_PREFIX}live`, base);
  url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:';
  return url.toString();
}

export class ApiError extends Error {
  /** Catalogue key (`api.error.*`) when the server sent one, else `null`. */
  readonly key: string | null;
  readonly issues: ValidationIssue[];
  constructor(
    readonly status: number,
    key: string | null,
    issues: ValidationIssue[] = [],
  ) {
    super(key ?? `HTTP ${status}`);
    this.name = 'ApiError';
    this.key = key;
    this.issues = issues;
  }
}

/**
 * Sent with every request: the server refuses a write without it (security review SEC-13). A
 * cross-site page cannot set a custom header without a CORS preflight, which SunCore never
 * answers.
 */
export const REQUEST_HEADER = { 'X-SunCore-Request': '1' } as const;

async function fetchOk(path: string, init?: RequestInit): Promise<Response> {
  let res: Response;
  try {
    res = await fetch(apiUrl(path), {
      ...init,
      headers: { Accept: 'application/json', ...(init?.headers ?? {}), ...REQUEST_HEADER },
    });
  } catch {
    throw new ApiError(0, 'api.error.network');
  }
  if (!res.ok) {
    let key: string | null = null;
    let issues: ValidationIssue[] = [];
    try {
      const body = (await res.json()) as { detail?: unknown; issues?: unknown };
      if (typeof body.detail === 'string') key = body.detail;
      if (Array.isArray(body.issues)) issues = body.issues as ValidationIssue[];
    } catch {
      // Non-JSON error body (e.g. a proxy page): fall through to the generic key.
    }
    throw new ApiError(res.status, key, issues);
  }
  return res;
}

export async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetchOk(path, init);
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

const JSON_HEADERS = { 'Content-Type': 'application/json' };

function send<T>(method: 'POST' | 'PUT', path: string, body?: unknown): Promise<T> {
  return request<T>(
    path,
    body === undefined ? { method } : { method, headers: JSON_HEADERS, body: JSON.stringify(body) },
  );
}

export const api = {
  info: () => request<Info>(`${API_PREFIX}info`),
  getSite: () => request<SiteConfig | null>(`${API_PREFIX}config/site`),
  putSite: (site: SiteConfig) =>
    request<SiteConfig>(`${API_PREFIX}config/site`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(site),
    }),
  entities: () => request<EntityCandidate[]>(`${API_PREFIX}entities`),
  /** Ranked entities for a site role (`grid_power`, `battery_soc`, ...). */
  entitiesForRole: (role: string, includeHidden = false) =>
    request<EntityCandidate[]>(
      `${API_PREFIX}entities${query({ role, include_hidden: includeHidden ? 'true' : undefined })}`,
    ),
  /**
   * Ranked entities for a template role; `deviceId` scopes `same_device_as` roles, `deviceName`
   * (name of the device already mapped) only ranks same-named candidates first.
   */
  entitiesForTemplate: (
    template: string,
    role: string,
    deviceId?: string,
    includeHidden = false,
    deviceName?: string,
  ) =>
    request<EntityCandidate[]>(
      `${API_PREFIX}entities${query({
        template,
        role,
        device_id: deviceId,
        device_name: deviceName,
        include_hidden: includeHidden ? 'true' : undefined,
      })}`,
    ),
  /** A config section; `null` while it was never stored. */
  getSection: <T>(section: ConfigSectionName) =>
    request<T | null>(`${API_PREFIX}config/${section}`),
  putSection: <T>(section: ConfigSectionName, body: T) =>
    request<T>(`${API_PREFIX}config/${section}`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }),
  history: (section: ConfigSectionName) =>
    request<ConfigHistoryEntry[]>(`${API_PREFIX}config/${section}/history`),
  restore: (section: ConfigSectionName, id: number) =>
    request<HistoryRestore>(`${API_PREFIX}config/${section}/history/${id}/restore`, {
      method: 'POST',
    }),
  /** The pseudonymised diagnostics export (`GET /api/v1/diagnostics`, Settings > Advanced). */
  diagnostics: () => request<Diagnostics>(`${API_PREFIX}diagnostics`),
  /** URL of the configuration export (a plain download link, resolved against the document). */
  exportUrl: (): string => apiUrl(`${API_PREFIX}config/export`).toString(),
  /** Import an export file (raw JSON text, validated by the server). */
  importConfig: (text: string) =>
    request<ImportResult>(`${API_PREFIX}config/import`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: text,
    }),
  templates: (kind?: TemplateKind) =>
    request<TemplateList>(`${API_PREFIX}templates${query({ kind })}`),
  template: (id: string) =>
    request<TemplateDetail>(`${API_PREFIX}templates/${encodeURIComponent(id)}`),
  energyPrefs: () => request<EnergyPrefs>(`${API_PREFIX}wizard/energy-prefs`),
  /** Battery adapters that fit the installed integrations, best first (ADR-0024). */
  batteryAdapters: () =>
    request<BatteryAdapterSuggestion[]>(`${API_PREFIX}wizard/battery-adapters`),
  /** Learned capacity and efficiency, and the SoC floor in force (ADR-0027). */
  batteryModel: () => request<BatteryModelView>(`${API_PREFIX}battery/model`),
  /** System check of the stored site, or of an unsaved one. */
  check: (site?: SiteConfig) =>
    request<CheckResult>(`${API_PREFIX}wizard/check`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(site ? { site } : {}),
    }),
  /** Live values of every entity in an unsaved SiteConfig or DeviceConfig fragment. */
  preview: (fragment: Record<string, unknown>) =>
    request<PreviewResult>(`${API_PREFIX}preview`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(fragment),
    }),
};

/** Answer of a verification command: the new view, or the reasons it was refused (409). */
export type VerificationAnswer =
  { ok: true; view: VerificationView } | { ok: false; reasons: Reason[] };

async function verificationCommand(path: string): Promise<VerificationAnswer> {
  let res: Response;
  try {
    res = await fetch(apiUrl(path), {
      method: 'POST',
      headers: { Accept: 'application/json', ...REQUEST_HEADER },
    });
  } catch {
    throw new ApiError(0, 'api.error.network');
  }
  if (res.status === 409) {
    let reasons: Reason[] = [];
    try {
      const body = (await res.json()) as { reasons?: unknown };
      if (Array.isArray(body.reasons)) reasons = body.reasons as Reason[];
    } catch {
      // not JSON: no reasons to show
    }
    return { ok: false, reasons };
  }
  if (!res.ok) {
    let key: string | null = null;
    try {
      const body = (await res.json()) as { detail?: unknown };
      if (typeof body.detail === 'string') key = body.detail;
    } catch {
      // not JSON
    }
    throw new ApiError(res.status, key);
  }
  return { ok: true, view: (await res.json()) as VerificationView };
}

/**
 * The inverter limit verification (PR 7-J). No command carries a body: the server alone
 * decides the test limit; every write goes through the safety gate as the user's intent.
 */
export const verificationApi = {
  get: () => request<VerificationView>(`${API_PREFIX}inverter/verification`),
  start: () => verificationCommand(`${API_PREFIX}inverter/verification`),
  confirm: () => verificationCommand(`${API_PREFIX}inverter/verification/confirm`),
  abort: () => verificationCommand(`${API_PREFIX}inverter/verification/abort`),
};

/** Labs (ADR-0030): a second SunCore with a made-up battery on the real values. The real SunCore
 * answers, one path up when asked from inside the lab. */
export const labApi = (inLab: boolean) => {
  const path = `${inLab ? '../' : ''}${API_PREFIX}lab`;
  return {
    get: () => request<Lab>(path),
    start: (settings: LabSettings) => send<Lab>('PUT', path, settings),
    stop: () => send<Lab>('POST', `${path}/stop`),
    reset: () => send<Lab>('POST', `${path}/reset`),
  };
};

export const controlApi = {
  state: () => request<ControlState>(`${API_PREFIX}control/state`),
  emergencyStop: () => send<{ active: boolean }>('POST', `${API_PREFIX}control/emergency-stop`),
  clearEmergencyStop: () =>
    send<{ active: boolean }>('POST', `${API_PREFIX}control/emergency-stop/clear`),
  override: (deviceId: string, command: OverrideCommand) =>
    send<DeviceControlState>(
      'POST',
      `${API_PREFIX}devices/${encodeURIComponent(deviceId)}/override`,
      command,
    ),
  proposals: () => request<Decision[]>(`${API_PREFIX}proposals`),
  confirmProposal: (intentId: string) =>
    send<Decision>('POST', `${API_PREFIX}proposals/${encodeURIComponent(intentId)}/confirm`),
  dismissProposal: (intentId: string) =>
    send<void>('POST', `${API_PREFIX}proposals/${encodeURIComponent(intentId)}/dismiss`),
  /** The decision log, newest first; `kinds` and `deviceId` filter on the server. */
  decisions: (
    opts: { limit?: number; deviceId?: string; kinds?: readonly DecisionKind[] } = {},
  ) => {
    const search = new URLSearchParams();
    search.set('limit', String(opts.limit ?? 100));
    if (opts.deviceId) search.set('device_id', opts.deviceId);
    for (const k of opts.kinds ?? []) search.append('kind', k);
    return request<Decision[]>(`${API_PREFIX}decisions?${search.toString()}`);
  },
  /** One page of the filtered decision log with the total and the row ids (for `explain`). */
  decisionPage: async (params: URLSearchParams): Promise<DecisionPage> => {
    const res = await fetchOk(`${API_PREFIX}decisions?${params.toString()}`);
    const items = (await res.json()) as Decision[];
    const total = Number(res.headers.get('X-Total-Count'));
    const ids = (res.headers.get('X-Decision-Ids') ?? '')
      .split(',')
      .filter((s) => s !== '')
      .map(Number);
    return {
      items,
      ids,
      total: Number.isFinite(total) && total >= items.length ? total : items.length,
    };
  },
  /** Plain download link of the filtered log as CSV. */
  decisionsCsvUrl: (params: URLSearchParams): string => {
    const url = apiUrl(`${API_PREFIX}decisions`);
    url.search = params.toString();
    url.searchParams.set('format', 'csv');
    return url.toString();
  },
  /** The "Why?" of one decision (row id from `decisionPage`). */
  explain: (id: number) =>
    request<DecisionExplain>(`${API_PREFIX}decisions/${encodeURIComponent(String(id))}/explain`),
  setGlobalMode: (mode: OperatingMode) =>
    request<OperationConfig>(`${API_PREFIX}operation/mode`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ mode }),
    }),
  /** The battery's mode; above shadow it needs the identity token of the control state. */
  setBatteryMode: (mode: OperatingMode, identity: string | null) =>
    request<OperationConfig>(`${API_PREFIX}operation/battery`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ mode, identity }),
    }),
  /** Charge the battery from the grid now (ADR-0024). */
  startBatteryCharge: (body: ManualChargeRequest) =>
    send<BatteryControlState>('POST', `${API_PREFIX}battery/charge`, body),
  cancelBatteryCharge: () =>
    request<BatteryControlState>(`${API_PREFIX}battery/charge`, { method: 'DELETE' }),
  setDeviceMode: (id: string, mode: OperatingMode, identity: string | null) =>
    request<OperationConfig>(`${API_PREFIX}operation/devices/${encodeURIComponent(id)}`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ mode, identity }),
    }),
};

/** EV mode and target, program jobs, grid status (PR 6-M). None of these writes a device. */
export const flexApi = {
  flex: (deviceId: string) =>
    request<FlexView>(`${API_PREFIX}devices/${encodeURIComponent(deviceId)}/flex`),
  setEv: (deviceId: string, mode: EvMode, target: EvTarget | null) =>
    send<EvState>('PUT', `${API_PREFIX}devices/${encodeURIComponent(deviceId)}/ev`, {
      mode,
      target,
    }),
  armProgram: (deviceId: string, deadline: string) =>
    send<ProgramJob>('POST', `${API_PREFIX}devices/${encodeURIComponent(deviceId)}/program/arm`, {
      deadline,
    }),
  cancelProgram: (deviceId: string) =>
    send<ProgramJob>('POST', `${API_PREFIX}devices/${encodeURIComponent(deviceId)}/program/cancel`),
  gridStatus: () => request<GridStatus>(`${API_PREFIX}grid/status`),
  gridEvents: (days = 30) =>
    request<GridEvents>(`${API_PREFIX}grid/events${query({ days: String(days) })}`),
};

/** MQTT entity surface and notifications (Phase 6). */
export const surfaceApi = {
  haEntities: () => request<HaEntitiesStatus>(`${API_PREFIX}ha-entities/status`),
  republish: () => send<{ republished: boolean }>('POST', `${API_PREFIX}ha-entities/republish`),
  notifications: () => request<NotificationsConfig>(`${API_PREFIX}notifications/settings`),
  putNotifications: (body: NotificationsConfig) =>
    send<NotificationsConfig>('PUT', `${API_PREFIX}notifications/settings`, body),
  notificationsStatus: () => request<NotificationsStatus>(`${API_PREFIX}notifications/status`),
  notificationsTest: () => send<NotificationTest>('POST', `${API_PREFIX}notifications/test`),
};

/** The planner and its inputs (WP9): plan, status, prices and forecasts (all read only). */
export const planApi = {
  plan: (hours = 48) => request<PlanView>(`${API_PREFIX}plan${query({ hours: String(hours) })}`),
  status: () => request<PlanStatus>(`${API_PREFIX}plan/status`),
  /** Ask for a new plan; the server debounces (`accepted: false` names the earliest start). */
  replan: () => send<ReplanAck>('POST', `${API_PREFIX}plan/replan`),
  prices: (hours = 48) =>
    request<PriceReport>(`${API_PREFIX}prices${query({ hours: String(hours) })}`),
  forecastPv: (hours = 48) =>
    request<PvForecastView>(`${API_PREFIX}forecast/pv${query({ hours: String(hours) })}`),
  forecastAccuracy: () => request<ForecastAccuracyView>(`${API_PREFIX}forecast/accuracy`),
  forecastRisk: () => request<RiskView>(`${API_PREFIX}forecast/risk`),
};

/** The parameter registry (expert mode): every tunable value with its hard range and tags. */
export const paramsApi = {
  list: () => request<ParamsListing>(`${API_PREFIX}params`),
  /** Change values; a changed `safety` parameter needs `confirmSafety` (422 otherwise). */
  put: (changes: Record<string, ParamValue>, confirmSafety = false) =>
    send<ParamsApplied>('PUT', `${API_PREFIX}params`, {
      changes,
      confirm_safety: confirmSafety,
    }),
  resetKey: (key: string) => send<ParamsApplied>('POST', `${API_PREFIX}params/reset`, { key }),
  resetGroup: (group: string) =>
    send<ParamsApplied>('POST', `${API_PREFIX}params/reset`, { group }),
};

export function query(params: Record<string, string | undefined>): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined) search.set(key, value);
  }
  const text = search.toString();
  return text ? `?${text}` : '';
}
