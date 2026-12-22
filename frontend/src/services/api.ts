import {
  HealthStatus,
  CDSReviewPackage,
  SAPCreationResult,
  DataPreviewResult,
  TransportRequestItem,
  IncrementalSyncResult,
  ExtractionStatusResult,
  ViewsWrapperMappingResponse,
  ExcelImportResponse,
  RequirementAnalysisResult,
  AnalyticalPlanRequest,
  AnalyticalPlanResponse,
  AnalyticalPlanApprovalRequest,
  AnalyticalPlanApprovalResponse,
  AnalyticalGenerateRequest,
  AnalyticalGenerationResultResponse,
  AnalyticalArtifactsResponse,
  AnalyticalArtifactLayer,
  AnalyticalPlanRecalculateRequest,
  AnalyticalPlanRecalculateResponse,
  CDSMetadataResolutionResponse,
  CDSViewMetadata,
  RequirementCoverageReport,
} from '../types';

const API_BASE = '/api/v1';

export async function fetchHealth(): Promise<HealthStatus> {
  const res = await fetch(`${API_BASE}/health`);
  if (!res.ok) {
    throw new Error(`Failed to fetch platform health: ${res.statusText}`);
  }
  return res.json();
}

export async function finalApproveProposal(payload: {
  requirement: string;
  selected_domains?: string[];
  required_fields?: any[];
  selected_views?: string[];
  field_mappings?: any[];
  join_paths?: any[];
  kpi?: any;
  artifact_name: string;
  package?: string;
  ddl_source: string;
  transport_request: string;
  reviewer?: string;
  comment?: string;
  review_id?: string;
  code_source?: string;
  original_user_code?: string;
}): Promise<CDSReviewPackage> {
  const res = await fetch(`${API_BASE}/reviews/final-approve`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
    },
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err?.detail || 'Failed to final approve proposal and synthesize review package');
  }
  return res.json();
}

export async function createCdsInSap(
  reviewId: string,
  transportRequest?: string
): Promise<SAPCreationResult> {
  const res = await fetch(`${API_BASE}/reviews/${reviewId}/create-sap`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
    },
    body: JSON.stringify({
      transport_request: transportRequest || null,
    }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    if (err?.detail && typeof err.detail === 'object') {
      return {
        success: false,
        status: err.detail.status || 'SAP_CREATE_FAILED',
        sap_object_name: err.detail.artifact_name || '',
        message: err.detail.message || 'Failed to execute SAP DEV creation',
        error: err.detail.message || 'Failed to execute SAP DEV creation',
        package: 'ZTRAINING_2026',
        review_id: reviewId,
        sap_write_performed: false,
      } as any;
    }
    const errMsg = typeof err?.detail === 'string' ? err.detail : 'Failed to execute SAP DEV creation';
    throw new Error(errMsg);
  }
  return res.json();
}

export async function importRequirementsFile(
  file: File,
  options?: {
    sheetName?: string;
    businessDomains?: string[];
    useLlmEnrichment?: boolean;
  }
): Promise<ExcelImportResponse> {
  const formData = new FormData();
  formData.append('file', file);
  if (options?.sheetName && options.sheetName.trim()) {
    formData.append('sheet_name', options.sheetName.trim());
  }
  if (options?.businessDomains && options.businessDomains.length > 0) {
    formData.append('business_domains', options.businessDomains.join(','));
  }
  if (options?.useLlmEnrichment) {
    formData.append('use_llm_enrichment', 'true');
  }

  // Do NOT set Content-Type manually: the browser adds the multipart boundary.
  const res = await fetch(`${API_BASE}/requirements/import-excel`, {
    method: 'POST',
    body: formData,
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    const detail =
      typeof err?.detail === 'string'
        ? err.detail
        : Array.isArray(err?.detail)
          ? err.detail.map((item: any) => item?.msg || String(item)).join('; ')
          : `Failed to import requirements file (${res.status})`;
    throw new Error(detail);
  }
  return res.json();
}

export async function extractFields(requirement: string, businessDomains?: string[]) {
  const res = await fetch(`${API_BASE}/requirements/extract-fields`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ requirement, business_domains: businessDomains }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err?.detail || 'Failed to extract requirement fields');
  }
  return res.json();
}

export async function runDiscovery(
  requirement: string,
  requiredFields: any[],
  searchMode: string = 'fast',
  useCache: boolean = true,
  selectedDomains?: string[],
  extractionEnabledOnly?: boolean,
  requireDeltaSupport?: boolean,
  standardOnly: boolean = true
) {
  const res = await fetch(`${API_BASE}/discovery/run`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      requirement,
      required_fields: requiredFields,
      search_mode: searchMode,
      use_cache: useCache,
      selected_domains: selectedDomains,
      extraction_enabled_only: extractionEnabledOnly,
      require_delta_support: requireDeltaSupport,
      standard_only: standardOnly,
    }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err?.detail || 'Discovery failed');
  }
  return res.json();
}

export async function fetchExtractionStatus(viewName: string): Promise<ExtractionStatusResult> {
  const res = await fetch(`${API_BASE}/discovery/extraction-status/${encodeURIComponent(viewName)}`);
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err?.detail || `Failed to fetch extraction status for ${viewName}`);
  }
  return res.json();
}

export async function directSearch(query: string) {
  const res = await fetch(`${API_BASE}/discovery/direct-search?q=${encodeURIComponent(query)}`);
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err?.detail || 'Direct CDS search failed');
  }
  return res.json();
}

export async function fetchViewDetails(viewName: string) {
  const res = await fetch(`${API_BASE}/discovery/view-details/${encodeURIComponent(viewName)}`);
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err?.detail || 'Failed to fetch view details');
  }
  return res.json();
}

export async function fetchLiveCdsSource(viewName: string, fields?: string[]) {
  const query = fields && fields.length > 0 ? `?fields=${encodeURIComponent(fields.join(','))}` : '';
  const res = await fetch(`${API_BASE}/discovery/source/${encodeURIComponent(viewName)}${query}`);
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err?.detail || 'Failed to fetch CDS source');
  }
  return res.json();
}

export async function generateFieldVariants(
  fieldName: string,
  requirement?: string,
  businessDomain?: string
): Promise<{
  name: string;
  field_type: string;
  underlying_concepts: string[];
  calculation_approach: string;
  variants: string[];
}> {
  const resolvedDomain = (businessDomain || 'Sales & Distribution').trim();
  const res = await fetch(`${API_BASE}/requirements/generate-field-variants`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      field_name: fieldName,
      requirement: requirement || '',
      domain: resolvedDomain,
      business_domains: [resolvedDomain],
    }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err?.detail || 'Failed to generate field variants');
  }
  return res.json();
}

export async function fetchMetadataStatus() {
  const res = await fetch(`${API_BASE}/discovery/metadata-status`);
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err?.detail || 'Failed to fetch metadata status');
  }
  return res.json();
}

export async function refreshMetadata() {
  const res = await fetch(`${API_BASE}/discovery/refresh-metadata`, { method: 'POST' });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err?.detail || 'Failed to refresh metadata');
  }
  return res.json();
}

export async function generateCdsCode(payload: {
  requirement: string;
  selected_views: string[];
  mappings: any[];
  join_paths?: any[];
  kpi?: any;
  artifact_name?: string;
}) {
  const res = await fetch(`${API_BASE}/requirements/generate-code`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err?.detail || 'Code generation failed');
  }
  return res.json();
}

export async function validateUserCode(code: string, verifiedContext: any) {
  const res = await fetch(`${API_BASE}/requirements/validate-user-code`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ code, verified_context: verifiedContext }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err?.detail || 'User code validation failed');
  }
  return res.json();
}

export async function regenerateCdsCode(payload: {
  current_code: string;
  feedback: string;
  verified_context?: any;
}) {
  const res = await fetch(`${API_BASE}/requirements/regenerate-code`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err?.detail || 'Code regeneration failed');
  }
  return res.json();
}

export async function validateArtifactName(name: string, pkg: string = 'ZTRAINING_2026') {
  const res = await fetch(`${API_BASE}/requirements/validate-artifact-name`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ name, package: pkg }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err?.detail || 'Artifact validation failed');
  }
  return res.json();
}

export async function directCreateInSap(payload: {
  name: string;
  package: string;
  source: string;
  transport_request: string;
}) {
  const res = await fetch(`${API_BASE}/reviews/direct-create-sap`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err?.detail || 'SAP ADT creation failed');
  }
  return res.json();
}

export async function fetchDataPreview(cdsName: string, maxRows: number = 10): Promise<DataPreviewResult> {
  const res = await fetch(`${API_BASE}/discovery/preview/${encodeURIComponent(cdsName)}?max_rows=${maxRows}`);
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err?.detail || `Failed to fetch data preview for ${cdsName}`);
  }
  return res.json();
}

export async function fetchTransportRequests(): Promise<TransportRequestItem[]> {
  const res = await fetch(`${API_BASE}/reviews/transports`);
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err?.detail || 'Failed to fetch transport requests from SAP');
  }
  return res.json();
}

export async function runIncrementalSync(prefixes?: string[], maxPerPrefix: number = 100): Promise<IncrementalSyncResult> {
  const res = await fetch(`${API_BASE}/discovery/sync-incremental`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ prefixes: prefixes || ['Z*', 'Y*'], max_per_prefix: maxPerPrefix }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err?.detail || 'Incremental synchronization failed');
  }
  return res.json();
}

export async function fetchTableLineage(
  tableName: string,
  extractionEnabledOnly: boolean = true,
  requireDeltaSupport: boolean = false,
  matchingMode: 'ANY' | 'ALL' = 'ANY',
  standardOnly: boolean = true
) {
  const clean = tableName.trim();
  const query = `?tables=${encodeURIComponent(clean)}&matching_mode=${matchingMode}&extraction_enabled_only=${extractionEnabledOnly}&require_delta_support=${requireDeltaSupport}&standard_only=${standardOnly}`;
  const res = await fetch(`${API_BASE}/discovery/table-lineage${query}`);
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err?.detail || `Failed to fetch lineage for table(s) ${tableName}`);
  }
  return res.json();
}

export async function classifyCdsView(cdsName: string) {
  const res = await fetch(`${API_BASE}/discovery/classify/${encodeURIComponent(cdsName)}`);
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err?.detail || `Failed to classify CDS view ${cdsName}`);
  }
  return res.json();
}

export async function fetchAllFieldsForViews(viewNames: string[]) {
  const res = await fetch(`${API_BASE}/discovery/all-fields`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ view_names: viewNames }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err?.detail || 'Failed to fetch fields for views');
  }
  return res.json();
}

export async function validateJoinConfiguration(
  selectedViews: string[],
  relationships: any[],
  outputFields?: any[]
) {
  const res = await fetch(`${API_BASE}/discovery/validate-joins`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      selected_views: selectedViews,
      relationships,
      output_fields: outputFields || null,
    }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err?.detail || 'Failed to validate join configuration');
  }
  return res.json();
}

export async function approveJoinConfiguration(
  selectedViews: string[],
  relationships: any[],
  outputFields?: any[]
) {
  const res = await fetch(`${API_BASE}/discovery/approve-joins`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      selected_views: selectedViews,
      relationships,
      output_fields: outputFields || null,
    }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err?.detail || 'Failed to approve join configuration');
  }
  return res.json();
}

export async function generateWrapperCode(payload: {
  requirement: string;
  selected_views: string[];
  mappings: any[];
  join_paths?: any[];
  output_fields?: any[];
  kpi?: any;
  artifact_name: string;
  wrapper_label: string;
  sql_view_name: string;
  join_configuration_approved: boolean;
  selected_views_original_ddl?: Record<string, string>;
}) {
  const res = await fetch(`${API_BASE}/requirements/generate-wrapper`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err?.detail || 'Failed to generate custom extraction wrapper');
  }
  return res.json();
}

export async function validateWrapperCode(payload: {
  code: string;
  source_cds_view_name: string;
  sql_view_name: string;
  wrapper_label: string;
  wrapper_cds_name: string;
}) {
  const res = await fetch(`${API_BASE}/requirements/validate-wrapper`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  const result = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(result?.detail || 'Failed to validate extraction wrapper');
  return result;
}

export async function createWrapperInSap(payload: {
  code: string;
  source_cds_view_name: string;
  sql_view_name: string;
  wrapper_label: string;
  wrapper_cds_name: string;
  package: string;
  transport_request: string;
  confirmed: boolean;
}) {
  const res = await fetch(`${API_BASE}/requirements/create-wrapper`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  const result = await res.json().catch(() => ({}));
  if (!res.ok) {
    const detail = result?.detail;
    throw new Error(typeof detail === 'string' ? detail : detail?.message || detail?.errors?.join(' ') || 'SAP CDS creation failed');
  }
  return result;
}

export async function fetchWrapperWriteCapability(transportRequest?: string): Promise<{
  write_enabled: boolean;
  reason?: string | null;
  eligible_transports?: Array<{ number: string; description?: string; owner?: string }>;
  transport_diagnostic?: string;
}> {
  const query = transportRequest ? `?transport_request=${encodeURIComponent(transportRequest)}` : '';
  const res = await fetch(`${API_BASE}/requirements/wrapper-write-capability${query}`);
  const result = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(result?.detail || 'Unable to read SAP write mode');
  return result;
}

export async function activateWrapperInSap(payload: {
  wrapper_cds_name: string;
  transport_request: string;
  confirmed: boolean;
}) {
  const res = await fetch(`${API_BASE}/requirements/activate-wrapper`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  const result = await res.json().catch(() => ({}));
  if (!res.ok) {
    const detail = result?.detail;
    throw new Error(typeof detail === 'string' ? detail : detail?.message || 'SAP CDS activation failed');
  }
  return result;
}

export async function validateMemoryOnly(code: string, verifiedContext: any) {
  const res = await fetch(`${API_BASE}/requirements/validate-memory`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ code, verified_context: verifiedContext }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err?.detail || 'In-memory validation failed');
  }
  return res.json();
}

export async function fetchViewsWrapperMapping(
  selectedViews: string[],
  requiredFields?: any[]
): Promise<ViewsWrapperMappingResponse> {
  const res = await fetch(`${API_BASE}/requirements/views-wrapper-mapping`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      selected_views: selectedViews,
      required_fields: requiredFields || null,
    }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err?.detail || 'Failed to fetch views wrapper mapping');
  }
  const payload = await res.json();
  // The API's persisted mapping contract is { success, views }, where each
  // row is a source CDS plus its registered wrapper and field mappings.
  // Convert that contract once here to the shape consumed by the mapping UI.
  const views = Array.isArray(payload?.views) ? payload.views : [];
  const views_mapping = views.map((view: any) => ({
    source_cds_view: view.source_cds_view,
    source_label: view.description || view.source_cds_view,
    data_extraction_status: view.data_extraction_status || 'UNKNOWN',
    result: view.data_extraction_status === 'TRUE'
      ? 'Extraction Enabled'
      : view.data_extraction_status === 'FALSE'
        ? 'Extraction Disabled'
        : view.has_wrapper ? 'Wrapper Created' : 'Wrapper Not Created',
    can_create_wrapper: view.can_create_wrapper === true,
    package: view.package || '',
    wrapper_cds_view: view.data_extraction_status === 'TRUE' || view.data_extraction_status === 'FALSE'
      ? 'Not Required'
      : view.has_wrapper ? view.wrapper_cds_view : 'Not Created',
    wrapper_sql_view_name: view.sql_view_name || '',
    wrapper_creation_status: view.data_extraction_status === 'TRUE' || view.data_extraction_status === 'FALSE'
      ? 'Not Required'
      : view.has_wrapper ? (view.wrapper_creation_status || 'Created') : 'Not Created',
    wrapper_activation_status: view.wrapper_activation_status || '',
    created_at: view.created_at,
    field_mappings: (view.mappings || []).map((mapping: any) => ({
      business_field: mapping.business_field || mapping.actual_field || '',
      source_field: mapping.actual_field || '',
      wrapper_target_field: mapping.wrapper_target_field || mapping.actual_field || '',
      field_label: mapping.field_label || '',
      data_type: mapping.data_type || '',
      length: mapping.length || 0,
      decimals: mapping.decimals || 0,
      is_key: Boolean(mapping.is_key),
      evidence: mapping.evidence || '',
    })),
  }));
  return {
    views_mapping,
    total_views: views_mapping.length,
    views_with_wrappers: views_mapping.filter((view: any) => view.wrapper_cds_view !== 'Not Created').length,
    views_without_wrappers: views_mapping.filter((view: any) => view.wrapper_cds_view === 'Not Created').length,
  };
}

// ============================================================================
// Analytical CDS Generation API (Slice 3D / Slice 3F)
// ============================================================================

const ANALYTICAL_BASE = `${API_BASE}/analytical-cds`;

export class AnalyticalApiError extends Error {
  public readonly status: number;
  public readonly code: string;
  public readonly detail: unknown;
  public readonly generationResult: AnalyticalGenerationResultResponse | null;

  constructor(
    message: string,
    status: number,
    code: string = 'ANALYTICAL_API_ERROR',
    detail: unknown = null,
    generationResult: AnalyticalGenerationResultResponse | null = null
  ) {
    super(message);
    this.name = 'AnalyticalApiError';
    this.status = status;
    this.code = code;
    this.detail = detail;
    this.generationResult = generationResult;
  }
}

function isGenerationResultPayload(obj: unknown): obj is AnalyticalGenerationResultResponse {
  return (
    typeof obj === 'object' &&
    obj !== null &&
    'generation_status' in obj &&
    'validation_status' in obj &&
    'result_id' in obj
  );
}

async function parseAnalyticalError(res: Response, fallbackMsg: string): Promise<AnalyticalApiError> {
  const body = await res.json().catch(() => ({}));
  const detail = body?.detail ?? body?.error ?? null;

  if (isGenerationResultPayload(detail)) {
    const primaryErr =
      detail.errors?.[0] ||
      detail.validation_errors?.[0] ||
      `${fallbackMsg} (status: ${detail.generation_status})`;
    return new AnalyticalApiError(
      primaryErr,
      res.status,
      detail.generation_status,
      detail,
      detail
    );
  }

  if (detail && typeof detail === 'object') {
    const d = detail as Record<string, unknown>;
    const msg =
      (typeof d.message === 'string' && d.message) ||
      (Array.isArray(d.blocking_reasons) && d.blocking_reasons.length > 0
        ? d.blocking_reasons.map(String).join('; ')
        : '') ||
      fallbackMsg;
    const code = typeof d.code === 'string' ? d.code : `HTTP_${res.status}`;
    return new AnalyticalApiError(msg, res.status, code, detail, null);
  }

  const msg = typeof detail === 'string' && detail.trim() ? detail : fallbackMsg;
  return new AnalyticalApiError(msg, res.status, `HTTP_${res.status}`, detail, null);
}

export async function analyzeRequirement(payload: {
  requirement: string;
  business_domains?: string[];
  source_type?: 'PLAIN_TEXT' | 'XLSX' | 'CSV';
  use_llm_enrichment?: boolean;
}): Promise<RequirementAnalysisResult> {
  const res = await fetch(`${API_BASE}/requirements/analyze`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      requirement: payload.requirement,
      business_domains: payload.business_domains || [],
      source_type: payload.source_type || 'PLAIN_TEXT',
      use_llm_enrichment: Boolean(payload.use_llm_enrichment),
    }),
  });
  if (!res.ok) {
    throw await parseAnalyticalError(res, `Failed to analyze requirement (${res.status})`);
  }
  return res.json();
}

export async function createAnalyticalPlan(
  payload: AnalyticalPlanRequest
): Promise<AnalyticalPlanResponse> {
  const res = await fetch(`${ANALYTICAL_BASE}/plan`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    throw await parseAnalyticalError(res, `Failed to create analytical plan (${res.status})`);
  }
  return res.json();
}

export async function getAnalyticalPlan(planId: string): Promise<AnalyticalPlanResponse> {
  const res = await fetch(`${ANALYTICAL_BASE}/plans/${encodeURIComponent(planId)}`);
  if (!res.ok) {
    throw await parseAnalyticalError(res, `Failed to retrieve analytical plan '${planId}' (${res.status})`);
  }
  return res.json();
}

export async function approveAnalyticalPlan(
  planId: string,
  payload: AnalyticalPlanApprovalRequest
): Promise<AnalyticalPlanApprovalResponse> {
  const res = await fetch(`${ANALYTICAL_BASE}/plans/${encodeURIComponent(planId)}/approve`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    throw await parseAnalyticalError(res, `Failed to submit approval decision (${res.status})`);
  }
  return res.json();
}

export async function generateAnalyticalCDS(
  planId: string,
  payload?: AnalyticalGenerateRequest
): Promise<AnalyticalGenerationResultResponse> {
  const res = await fetch(`${ANALYTICAL_BASE}/plans/${encodeURIComponent(planId)}/generate`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload || {}),
  });
  if (!res.ok) {
    throw await parseAnalyticalError(res, `Failed to generate analytical CDS (${res.status})`);
  }
  return res.json();
}

export async function getAnalyticalGenerationResult(
  planId: string
): Promise<AnalyticalGenerationResultResponse> {
  const res = await fetch(`${ANALYTICAL_BASE}/plans/${encodeURIComponent(planId)}/result`);
  if (!res.ok) {
    throw await parseAnalyticalError(res, `Failed to retrieve generation result (${res.status})`);
  }
  return res.json();
}

export async function fetchResolvedViewMetadata(
  viewName: string
): Promise<CDSMetadataResolutionResponse> {
  const res = await fetch(
    `${API_BASE}/discovery/view-metadata/${encodeURIComponent(viewName)}`
  );
  if (!res.ok) {
    throw await parseAnalyticalError(
      res,
      `Failed to resolve metadata for CDS view '${viewName}' (${res.status})`
    );
  }
  return res.json();
}

export async function getAnalyticalRequirementCoverage(
  planId: string
): Promise<RequirementCoverageReport> {
  const res = await fetch(
    `${ANALYTICAL_BASE}/plans/${encodeURIComponent(planId)}/coverage`
  );
  if (!res.ok) {
    throw await parseAnalyticalError(
      res,
      `Failed to load requirement coverage for plan '${planId}' (${res.status})`
    );
  }
  return res.json();
}

export async function recalculateAnalyticalModel(
  planId: string,
  selectedViews: string[],
  options?: {
    rejectedViews?: string[];
    additionalDiscoveredViews?: CDSViewMetadata[];
    desiredCubeName?: string;
    desiredQueryName?: string;
  }
): Promise<AnalyticalPlanRecalculateResponse> {
  const payload: AnalyticalPlanRecalculateRequest = {
    selected_additional_views: selectedViews,
    ...(options?.rejectedViews && options.rejectedViews.length > 0
      ? { rejected_views: options.rejectedViews }
      : {}),
    ...(options?.additionalDiscoveredViews && options.additionalDiscoveredViews.length > 0
      ? { additional_discovered_views: options.additionalDiscoveredViews }
      : {}),
    ...(options?.desiredCubeName ? { desired_cube_name: options.desiredCubeName } : {}),
    ...(options?.desiredQueryName ? { desired_query_name: options.desiredQueryName } : {}),
  };
  const res = await fetch(
    `${ANALYTICAL_BASE}/plans/${encodeURIComponent(planId)}/recalculate`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    }
  );
  if (!res.ok) {
    throw await parseAnalyticalError(
      res,
      `Failed to recalculate analytical model for plan '${planId}' (${res.status})`
    );
  }
  return res.json();
}

export async function getAnalyticalArtifacts(
  planId: string,
  layer: AnalyticalArtifactLayer = 'ALL'
): Promise<AnalyticalArtifactsResponse> {
  const res = await fetch(
    `${ANALYTICAL_BASE}/plans/${encodeURIComponent(planId)}/artifacts?layer=${encodeURIComponent(layer)}`
  );
  if (!res.ok) {
    throw await parseAnalyticalError(res, `Failed to retrieve generated artifacts (${res.status})`);
  }
  return res.json();
}

// ============================================================================
// Streamlined LLM-Driven Analytical CDS Flow (Plan -> Code -> Validate -> ADT)
// ============================================================================

export async function createLLMAnalyticalPlan(payload: {
  requirement_text: string;
  discovered_views: CDSViewMetadata[];
  sap_release?: '2023' | '2025';
  cube_name?: string;
  query_name?: string;
  user_feedback?: string;
  previous_plan?: Record<string, any>;
  requirement_analysis?: Record<string, any> | null;
  fields_by_view_hints?: Record<string, any>;
  join_hints?: string;
}): Promise<Record<string, any>> {
  const res = await fetch(`${ANALYTICAL_BASE}/llm-plan`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    throw await parseAnalyticalError(res, `Failed to generate AI analytical plan (${res.status})`);
  }
  return res.json();
}

export async function generateLLMAnalyticalCode(payload: {
  approved_plan: Record<string, any>;
  discovered_views: CDSViewMetadata[];
  sap_release?: '2023' | '2025';
  user_feedback?: string;
  validation_errors?: string[];
  current_cube_ddl?: string;
  current_query_ddl?: string;
}): Promise<{
  model_used: string;
  cube_cds_name: string;
  cube_ddl_source: string;
  query_cds_name: string;
  query_ddl_source: string;
  explanation: string;
  syntax_validation: {
    valid: boolean;
    sap_release: string;
    errors: string[];
    warnings: string[];
    cube_errors: string[];
    cube_warnings: string[];
    query_errors: string[];
    query_warnings: string[];
  };
}> {
  const res = await fetch(`${ANALYTICAL_BASE}/llm-generate`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    throw await parseAnalyticalError(res, `Failed to generate ABAP CDS code (${res.status})`);
  }
  return res.json();
}

export async function validateLLMAnalyticalCode(payload: {
  cube_name: string;
  cube_ddl: string;
  query_name: string;
  query_ddl: string;
  discovered_views: CDSViewMetadata[];
  sap_release?: '2023' | '2025';
}): Promise<{
  valid: boolean;
  sap_release: string;
  errors: string[];
  warnings: string[];
  cube_errors: string[];
  cube_warnings: string[];
  query_errors: string[];
  query_warnings: string[];
}> {
  const res = await fetch(`${ANALYTICAL_BASE}/llm-validate`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    throw await parseAnalyticalError(res, `Failed to validate ABAP CDS code (${res.status})`);
  }
  return res.json();
}

export async function fetchAnalyticalADTStatus(): Promise<{
  write_enabled: boolean;
  reason: string | null;
  sap_system_id: string;
  sap_client: string;
  default_package: string;
  eligible_transports: Array<{
    number: string;
    description?: string;
    owner?: string;
    status?: string;
  }>;
}> {
  const res = await fetch(`${ANALYTICAL_BASE}/adt-status`);
  if (!res.ok) {
    throw await parseAnalyticalError(res, `Failed to check SAP ADT status (${res.status})`);
  }
  return res.json();
}

export async function pushAnalyticalToADT(payload: {
  deployment_mode: 'CUBE_ONLY' | 'QUERY_ONLY' | 'BOTH';
  cube_name: string;
  cube_ddl: string;
  query_name: string;
  query_ddl: string;
  package: string;
  transport_request: string;
  cube_description?: string;
  query_description?: string;
  activate?: boolean;
  confirmed: boolean;
}): Promise<{
  success: boolean;
  package: string;
  transport_request: string;
  cube: {
    name: string;
    success: boolean;
    shell_created: boolean;
    source_uploaded: boolean;
    source_verified: boolean;
    activation_status: string;
    object_url: string;
    errors: string[];
  };
  query: {
    name: string;
    success: boolean;
    shell_created: boolean;
    source_uploaded: boolean;
    source_verified: boolean;
    activation_status: string;
    object_url: string;
    errors: string[];
  } | null;
  message: string;
}> {
  const res = await fetch(`${ANALYTICAL_BASE}/push-adt`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    throw await parseAnalyticalError(res, `Failed to push CDS objects to SAP ADT (${res.status})`);
  }
  return res.json();
}



