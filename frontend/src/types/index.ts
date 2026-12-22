export type DecisionAction = 'REUSE' | 'EXTEND' | 'CREATE' | 'INSUFFICIENT_EVIDENCE';

export type EvidenceLevel =
  | 'LEVEL_1_EXACT_FIELD'
  | 'LEVEL_2_LABEL_MATCH'
  | 'LEVEL_3_VERIFIED_ASSOCIATION'
  | 'LEVEL_4_HEURISTIC_SYNONYM'
  | 'LEVEL_5_UNVERIFIED_SUGGESTION'
  | 'LEVEL_6_MISSING';

export interface HealthStatus {
  status: string;
  app_name: string;
  version: string;
  environment: string;
  timestamp: string;
  database: {
    status: string;
    driver: string;
  };
  sap_connector: {
    status: string;
    system_id: string;
    client: string;
    s4hana_release: string;
    s4core_release: string;
    basis_release: string;
    is_connected: boolean;
  };
}

export interface BusinessRequirement {
  id: string;
  title: string;
  description: string;
  business_domain: string;
  target_use_case: string;
  required_entities: string[];
  required_fields: string[];
  filter_criteria: string[];
  created_at: string;
}

export interface StructuredRequirement {
  dimensions: string[];
  measures: string[];
  attributes: string[];
  parameters: string[];
  filters: string[];
  all_requested_concepts: string[];
}

export interface CDSAnnotationMetadata {
  name: string;
  value: any;
  scope: string;
  raw_text?: string;
  evidence_level: EvidenceLevel;
}

export interface CDSFieldMetadata {
  name: string;
  alias?: string;
  source_expression?: string;
  is_key: boolean;
  data_type?: string;
  abap_type: string;
  length: number;
  decimals: number;
  description: string;
  annotations?: Record<string, any>;
  evidence_level: EvidenceLevel;
  evidence_source: string;
  evidence_detail?: string;
}

export interface CDSAssociationMetadata {
  name: string;
  target_entity: string;
  cardinality: string;
  on_condition: string;
  is_exposed: boolean;
  evidence_level: EvidenceLevel;
  evidence_source: string;
  evidence_detail?: string;
}

export type CDSConstructType = 'CLASSIC_VIEW' | 'VIEW_ENTITY' | 'UNKNOWN';

export interface CDSViewMetadata {
  view_name: string;
  description: string;
  object_type: string;
  source_type: string;
  cds_construct_type?: CDSConstructType;
  version: string;
  package?: string;
  application_component?: string;
  domain?: string;
  layer: 'BASIC' | 'COMPOSITE' | 'CONSUMPTION' | 'EXTENSION';
  sql_view_name?: string;
  source_tables: string[];
  parameters: Array<{ name: string; type?: string; data_type?: string }>;
  fields: CDSFieldMetadata[];
  associations: CDSAssociationMetadata[];
  annotations: CDSAnnotationMetadata[];
  raw_source?: string;
  evidence_level: EvidenceLevel;
  evidence_source: string;
  parsed_at: string;
}

export interface CDSCandidate {
  view_name: string;
  sql_view_name?: string;
  description: string;
  layer: 'BASIC' | 'COMPOSITE' | 'CONSUMPTION';
  release_status: string;
  confidence_score: number;
  source_tables: string[];
  associations: string[];
  available_fields: string[];
  key_fields: string[];
  is_extendable: boolean;
  package?: string;
  application_component?: string;
  domain?: string;
  object_type?: string;
  source_type?: string;
  cds_construct_type?: CDSConstructType;
  version?: string;
  structured_metadata?: CDSViewMetadata;
  field_details?: CDSFieldMetadata[];
  association_details?: CDSAssociationMetadata[];
  annotation_details?: CDSAnnotationMetadata[];
  // Authoritative SAP Data Extraction Metadata (I_DataExtractionEnabledView)
  data_extraction_enabled?: boolean;
  extraction_status?: 'VERIFIED_ENABLED' | 'VERIFIED_NOT_ENABLED' | 'UNVERIFIED' | string;
  delta_cdc_supported?: boolean;
  is_sap_released_view?: boolean;
  extraction_details?: string;
  component_extraction_statuses?: ComponentExtractionStatus[];
}

export interface ComponentExtractionStatus {
  cds_name: string;
  status: 'TRUE' | 'FALSE' | 'UNKNOWN';
  annotation_status: 'TRUE' | 'FALSE' | 'UNKNOWN';
  sap_metadata_status: 'TRUE' | 'FALSE' | 'UNKNOWN';
  evidence: string[];
  sap_description?: string;
  can_create_extraction_wrapper?: boolean;
}

export interface ExtractionFilteringStats {
  filtered_single_count?: number;
  filtered_multi_count?: number;
  excluded_single_count?: number;
  excluded_multi_count?: number;
  require_delta_support?: boolean;
  metadata_complete?: boolean;
  error?: string;
}

export interface ExtractionStatusResult {
  cds_name: string;
  extraction_status: 'VERIFIED_ENABLED' | 'VERIFIED_NOT_ENABLED' | 'UNVERIFIED' | string;
  data_extraction_enabled: boolean | null;
  status?: 'TRUE' | 'FALSE' | 'UNKNOWN';
  can_create_extraction_wrapper?: boolean;
  annotation_status?: 'TRUE' | 'FALSE' | 'UNKNOWN';
  sap_metadata_status?: 'TRUE' | 'FALSE' | 'UNKNOWN';
  evidence?: string[];
  sap_description?: string;
  description?: string;
  is_sap_released_view?: boolean;
  delta_cdc_supported?: boolean;
  error?: string;
}

export interface FieldMapping {
  requirement_field: string;
  matched_field?: string;
  source_entity?: string;
  data_type?: string;
  mapping_type: 'DIRECT_MATCH' | 'ASSOCIATION_HOP' | 'CALCULATED' | 'MISSING' | 'UNRESOLVED';
  evidence_level: EvidenceLevel;
  evidence_detail: string;
  association_target_view?: string;
  association_target_field?: string;
  confidence: number;
}

export interface CandidateEvaluation {
  candidate: CDSCandidate;
  rank: number;
  rank_score: number;
  coverage_percentage: number;
  matched_concepts: string[];
  missing_concepts: string[];
  field_mappings: FieldMapping[];
  scoring_breakdown: Record<string, number>;
  is_extension_viable: boolean;
  suitability_reason: string;
}

export interface Decision {
  id: string;
  requirement_id: string;
  action: DecisionAction;
  recommended_view?: string;
  confidence_score: number;
  fit_percentage: number;
  rationale: string;
  missing_fields: string[];
  proposed_new_view_name?: string;
  proposed_extension_name?: string;
  proposed_sql_view_append_name?: string;
  requires_composition?: boolean;
  complementary_views?: string[];
  evaluated_candidates?: CandidateEvaluation[];
  structured_requirement?: StructuredRequirement;
  evidence_summary?: string[];
  warnings?: string[];
  tradeoffs: string[];
  human_approval_required: boolean;
  is_approved: boolean;
  approved_by?: string;
}

export type DraftElementType =
  | 'SOURCE_VIEW'
  | 'FIELD'
  | 'ASSOCIATION'
  | 'PARAMETER'
  | 'ANNOTATION'
  | 'FILTER';

export interface ElementEvidenceRecord {
  element_name: string;
  element_type: DraftElementType;
  source_entity?: string;
  relationship?: string;
  evidence_level: EvidenceLevel;
  evidence_detail: string;
  confidence: number;
  is_verified: boolean;
}

export interface DraftFieldElement {
  field_name: string;
  alias?: string;
  source_expression: string;
  source_entity: string;
  data_type?: string;
  is_key: boolean;
  evidence: ElementEvidenceRecord;
}

export interface DraftAssociationElement {
  association_name: string;
  target_entity: string;
  cardinality: string;
  on_condition: string;
  is_verified: boolean;
  evidence: ElementEvidenceRecord;
}

export interface DraftParameterElement {
  parameter_name: string;
  data_type: string;
  default_value?: string;
  evidence: ElementEvidenceRecord;
}

export type SAPValidationStatus =
  | 'PASS'
  | 'WARNING'
  | 'ERROR'
  | 'UNAVAILABLE'
  | 'INSUFFICIENT_EVIDENCE';

export interface SAPCheckMessage {
  uri?: string;
  severity: string;
  short_text: string;
  msgid?: string;
  msgno?: string;
  variables: string[];
  line?: number;
  column?: number;
  raw_safe_metadata?: Record<string, any>;
}

export interface SAPCheckrunResult {
  status: SAPValidationStatus;
  reporter?: string;
  triggering_uri?: string;
  check_report_status?: string;
  messages: SAPCheckMessage[];
  http_status?: number;
  content_type?: string;
  reason?: string;
}

export interface SAPReviewCheckrunResult {
  review_id: string;
  sap_object_name: string;
  status: SAPValidationStatus;
  success: boolean;
  check_report_status?: string;
  blocking_errors: number;
  warnings: number;
  information: number;
  messages: SAPCheckMessage[];
  timestamp: string;
  source_hash?: string;
  http_status?: number;
  reason?: string;
}


export interface ValidationResult {
  is_valid: boolean;
  syntax_errors: string[];
  naming_convention_violations: string[];
  clean_core_compliance_score: number;
  governance_warnings: string[];
  details: Array<{ check: string; passed: boolean; detail: string }>;
  sap_validation_status?: SAPValidationStatus;
  sap_checkrun_result?: SAPCheckrunResult;
  sap_checkrun_reason?: string;
}

export interface CDSDraft {
  id: string;
  requirement_id: string;
  decision_action: DecisionAction;
  object_name: string;
  object_type: string;
  sql_view_append_name?: string;
  proposed_layer: 'BASIC' | 'COMPOSITE' | 'CONSUMPTION';
  source_views: string[];
  fields: DraftFieldElement[];
  associations: DraftAssociationElement[];
  parameters: DraftParameterElement[];
  filters: string[];
  annotations: Record<string, any>;
  ddl_source: string;
  evidence_per_element: ElementEvidenceRecord[];
  warnings: string[];
  validation_errors: string[];
  generation_status: string;
  sap_validation_status?: SAPValidationStatus;
  unresolved_items: string[];
  created_at: string;
}

export type ReviewStatus = 'PENDING_REVIEW' | 'APPROVED' | 'REJECTED' | 'CHANGES_REQUESTED';

export interface ReviewAuditEvent {
  id: string;
  action: string;
  previous_status: ReviewStatus;
  new_status: ReviewStatus;
  timestamp: string;
  reviewer: string;
  reason?: string;
  decision_action: DecisionAction;
  details?: Record<string, any>;
}

export interface CDSReviewPackage {
  review_id: string;
  requirement_id: string;
  created_at: string;
  status: ReviewStatus;
  reviewer?: string;
  review_comment?: string;
  review_timestamp?: string;
  can_approve: boolean;
  blocking_reasons: string[];
  approval_confirmation_notice: string;

  // 1. Requirement Section
  original_requirement: BusinessRequirement;
  normalized_requirement?: StructuredRequirement;
  dimensions: string[];
  measures: string[];
  filters: string[];

  // 2. SAP Evidence Section
  selected_candidate?: CDSCandidate;
  candidate_package?: string;
  candidate_object_type?: string;
  candidate_release_status?: string;
  structured_metadata?: CDSViewMetadata;
  real_fields: CDSFieldMetadata[];
  associations: CDSAssociationMetadata[];
  evidence_levels: string[];

  // 3. Mapping Section
  field_mappings: FieldMapping[];
  mapping_warnings: string[];

  // 4. Decision Section
  decision: Decision;
  decision_action: DecisionAction;
  decision_confidence: number;
  decision_rationale: string;
  missing_fields: string[];
  decision_warnings: string[];

  // 5. Generated Artifact Section
  cds_draft?: CDSDraft;
  object_name?: string;
  object_type?: string;
  sql_view_append_name?: string;
  ddl_source?: string;
  generation_warnings: string[];

  // 6. Validation Section
  validation_result?: ValidationResult;
  is_valid: boolean;
  sap_validation_status?: SAPValidationStatus;
  diagnostics: Array<{ check: string; passed: boolean; detail: string }>;
  errors: string[];
  warnings: string[];
  latest_sap_checkrun?: SAPReviewCheckrunResult | null;

  // 7. Audit Section
  audit_events: ReviewAuditEvent[];
}

export interface PipelineResult {
  requirement: BusinessRequirement;
  structured_requirement?: StructuredRequirement;
  evaluated_candidates?: CandidateEvaluation[];
  decision: Decision;
  generated_code_preview: string;
  cds_draft?: CDSDraft;
  validation_result?: ValidationResult;
  current_step: string;
  audit_events_count: number;
  discovery_status?: string;
  mapping_warnings?: string[];
  errors?: string[];
  review_id?: string;
  review_status?: ReviewStatus;
  can_approve?: boolean;
}

export interface SAPCreationResult {
  success: boolean;
  operation?: string;
  review_id?: string;
  sap_object_name?: string;
  name?: string;
  repository_uri?: string;
  object_type?: string;
  package?: string;
  activation_status?: string;
  transport_request?: string;
  sap_http_status?: number;
  sap_write_performed?: boolean;
  diagnostics?: Array<{ step: string; passed: boolean; detail: string }>;
  error_message?: string;
  status?: string;
  message?: string;
  error?: string;
}

export interface SAPActivationResult {
  success: boolean;
  review_id: string;
  sap_object_name: string;
  repository_uri?: string;
  activation_status: string;
  transport_request?: string;
  sap_http_status?: number;
  sap_write_performed: boolean;
  diagnostics: Array<Record<string, any>>;
  syntax_messages: Array<Record<string, any>>;
  error_message?: string;
  activated_at?: string;
}

export interface DataPreviewResult {
  cds_name: string;
  total_rows: number;
  columns: string[];
  rows: Array<Record<string, any>>;
}

export interface TransportRequestItem {
  number: string;
  owner: string;
  description: string;
  status: string;
  type: string;
  is_default?: boolean;
}

export interface IncrementalSyncResult {
  success: boolean;
  prefixes: string[];
  new_views_count: number;
  updated_views_count: number;
  new_views: string[];
  elapsed_seconds: number;
  timestamp: string;
}

export type CDSClassificationType = 'BASIC' | 'COMPOSITE' | 'CONSUMPTION' | 'PARAMETERIZED' | 'UNKNOWN';

export type WorkflowStatus =
  | 'REQUIREMENT_ANALYSIS_STARTED'
  | 'REQUIRED_FIELDS_EXTRACTED'
  | 'EXTRACTION_FIRST_SEARCH_STARTED'
  | 'EXISTING_EXTRACTION_ENABLED_CDS'
  | 'FALLBACK_CATALOG_SEARCH_STARTED'
  | 'BASIC_CDS_DISCOVERY_COMPLETED'
  | 'SOURCE_SELECTION_PENDING'
  | 'SOURCE_CDS_APPROVED'
  | 'JOIN_CONFIGURATION_PENDING'
  | 'JOIN_CONFIGURATION_APPROVED'
  | 'WRAPPER_GENERATION_STARTED'
  | 'WRAPPER_GENERATED'
  | 'STATIC_VALIDATION_PASSED'
  | 'SAP_SOURCE_ONLY_VALIDATION_UNSUPPORTED'
  | 'VALIDATION_FAILED'
  | 'FINAL_HUMAN_REVIEW_PENDING'
  | 'FINAL_APPROVAL_GRANTED'
  | 'SAVED_INACTIVE'
  | 'CHECKRUN_PASSED'
  | 'ACTIVATED_IN_SAP_DEV'
  | 'EXTRACTION_ENABLED_VERIFIED'
  | 'NO_SOLUTION';

export interface ClassificationResult {
  cds_name: string;
  classification: CDSClassificationType;
  classification_evidence: string;
  is_basic: boolean;
  is_parameterized: boolean;
  vdm_view_type_annotation?: string;
  parameter_count?: number;
  parameters?: string[];
  vdm_evidence_detail?: string;
}

export interface OutputFieldSelection {
  field_name: string;
  source_cds: string;
  data_type: string;
  length?: number | null;
  decimals?: number | null;
  is_key: boolean;
  field_label?: string;
  selected_for_output: boolean;
  output_alias?: string | null;
}

export interface JoinCondition {
  left_field: string;
  right_field: string;
  operator?: string;
  logic_operator?: string;
}

export interface JoinRelationship {
  left_cds: string;
  right_cds: string;
  join_type: string;
  conditions: JoinCondition[];
  cardinality?: string;
  relationship_evidence_type?: string;
  evidence_detail?: string;
  is_user_edited?: boolean;
}

export interface JoinValidationIssue {
  code: string;
  message: string;
  severity: 'ERROR' | 'WARNING' | 'INFO';
  left_cds?: string;
  right_cds?: string;
  field?: string;
}

export interface JoinValidationResult {
  is_valid: boolean;
  status: WorkflowStatus;
  errors: JoinValidationIssue[];
  warnings: JoinValidationIssue[];
  relationships: JoinRelationship[];
  output_fields: OutputFieldSelection[];
  requires_approval: boolean;
  is_approved: boolean;
}

export interface CorrectionLoopAttempt {
  attempt: number;
  prompt_focus?: string;
  generated_code?: string;
  errors_count: number;
  warnings_count: number;
  errors: Array<{ rule: string; message: string; line_number?: number }>;
  valid: boolean;
}

export interface WrapperGenerationResult {
  code: string;
  explanation: string;
  artifact_name: string;
  validation: {
    valid: boolean;
    errors: Array<{ rule: string; message: string; line_number?: number }>;
    warnings: Array<{ rule: string; message: string; line_number?: number }>;
    status?: string;
  };
  sap_source_validation_status?: string;
  sap_source_validation_investigation?: string;
  correction_attempts_count: number;
  correction_history?: CorrectionLoopAttempt[];
  status: WorkflowStatus;
}
export interface ViewWrapperFieldMapping {
  business_field: string;
  source_field: string;
  wrapper_target_field: string;
  field_label: string;
  data_type: string;
  length: number;
  decimals: number;
  is_key: boolean;
  evidence: string;
}

export interface ViewWrapperMappingItem {
  source_cds_view: string;
  source_label: string;
  data_extraction_status?: 'TRUE' | 'FALSE' | 'UNKNOWN';
  result?: string;
  can_create_wrapper?: boolean;
  package: string;
  wrapper_cds_view: string;
  wrapper_sql_view_name: string;
  wrapper_creation_status: string;
  wrapper_activation_status: string;
  created_at?: string;
  field_mappings: ViewWrapperFieldMapping[];
}

export interface ViewsWrapperMappingResponse {
  views_mapping: ViewWrapperMappingItem[];
  total_views: number;
  views_with_wrappers: number;
  views_without_wrappers: number;
}

// ============================================================================
// Requirement Intelligence (Slice 1 & Slice 2)
// ============================================================================

export type MetadataVerificationStatus =
  | 'VERIFIED_IN_CATALOG'
  | 'VERIFIED_IN_ADT'
  | 'PARTIAL'
  | 'REQUIRES_VALIDATION'
  | 'NOT_FOUND'
  | 'UNCHECKED';

export interface ExcelParsedRow {
  req_number: string;
  req_details: string;
  system_to_get: string;
  kpi_details: string;
  kpi_conditions: string;
  dashboard_count_pages: string;
  sme: string;
  source_requirement_id?: string | null;
  source_sheet?: string | null;
  source_row_number?: number | null;
  extra_columns?: Record<string, string>;
}

export interface RequiredFieldPayload {
  name: string;
  variants: string[];
  field_type: string;
  underlying_concepts: string[];
  calculation_approach: string;
  concept?: string;
  semantic_type?: 'MEASURE' | 'DIMENSION' | 'REQUIREMENT' | null;
  classification?: string;
  suggested_sap_table?: string | null;
  suggested_sap_field?: string | null;
  verified_cds_view?: string | null;
  verified_cds_field?: string | null;
  verification_status: MetadataVerificationStatus;
  origin?: string;
  evidence?: string;
  validation_note?: string;
  source_requirement_id?: string | null;
  source_requirement_ids?: string[];
  req_number?: string | null;
  source_sheet?: string | null;
  source_row_number?: number | null;
  metadata?: Record<string, unknown>;
}

export interface RequirementDimensionSpec {
  name: string;
  category: string;
  time_basis?: string | null;
  primary_sap_table?: string | null;
  primary_sap_field?: string | null;
  suggested_cds_view?: string | null;
  suggested_cds_element?: string | null;
  business_aliases?: string[];
  is_supporting?: boolean;
  requirement_origin?: string;
  verification_status: MetadataVerificationStatus;
  validation_note?: string;
  source_requirement_id?: string | null;
  req_number?: string | null;
  source_sheet?: string | null;
  source_row_number?: number | null;
}

export interface RequirementRowAnalysisResult {
  source_requirement_id?: string | null;
  req_number?: string | null;
  source_sheet?: string | null;
  source_row_number?: number | null;
  domain: string;
  entities: string[];
  detected_tables: string[];
  measures: string[];
  dimensions: string[];
  dashboard_pages?: string;
  paragraph_text?: string;
}

export interface RequirementAnalysisStageStatus {
  stage: string;
  status: 'completed' | 'scaffolded' | 'skipped' | 'failed';
  detail: string;
}

export interface RequirementAnalysisResult {
  status: 'foundation_ready' | 'completed' | 'partial';
  source_type: 'PLAIN_TEXT' | 'XLSX' | 'CSV';
  s4hana_release: string;
  domain: string;
  domains: string[];
  entities: string[];
  detected_tables: string[];
  detected_views: string[];
  required_fields: RequiredFieldPayload[];
  kpi_catalog_details?: Array<Record<string, any>>;
  dashboard_pages?: string;
  out_of_scope?: string[];
  optional_extensions?: string[];
  external_dependencies?: string[];
  configuration_parameters?: Array<Record<string, any>>;
  requirement_results: RequirementRowAnalysisResult[];
  completeness_validation?: Record<string, any>;
  dimension_analysis?: {
    business_dimensions: RequirementDimensionSpec[];
    supporting_dimensions: RequirementDimensionSpec[];
    measure_to_dimension_map: Array<Record<string, any>>;
  };
  semantic_blueprint?: {
    domain: string;
    domains: string[];
    detected_tables: string[];
    detected_views: string[];
    measures: Array<Record<string, any>>;
    calculated_measures: Array<Record<string, any>>;
    dimensions: Array<Record<string, any>>;
    time_dimensions: Array<Record<string, any>>;
    supporting_joins?: Array<Record<string, any>>;
  };
  metadata_validation?: {
    catalog_available: boolean;
    catalog_path: string;
    live_adt_checked: boolean;
    s4hana_release: string;
    verified_count: number;
    partial_count: number;
    requires_validation_count: number;
    not_found_count: number;
    results: Array<Record<string, any>>;
  };
  stages: RequirementAnalysisStageStatus[];
  warnings: string[];
  llm_enrichment_used: boolean;
}

export interface ExcelImportResponse {
  filename: string;
  source_type: 'XLSX' | 'CSV';
  headers: string[];
  sheet_names: string[];
  selected_sheet?: string | null;
  rows: ExcelParsedRow[];
  row_count: number;
  warnings: string[];
  analysis: RequirementAnalysisResult;
}

// ============================================================================
// Analytical CDS Generation (Slice 3D / Slice 3F)
// Mirrors backend Pydantic schemas in src/api/routes/analytical_cds.py and
// src/services/analytical_cds_generation/models.py verbatim.
// ============================================================================

export type AnalyticalQueryType = 'TRANSIENT_ANALYTICAL_QUERY' | 'CLASSIC_ANALYTICAL_QUERY';
export type AnalyticalAuthCheck = '#CHECK' | '#NOT_REQUIRED' | '#PRIVILEGED_ONLY';
export type AnalyticalApprovalAction = 'APPROVE' | 'REJECT';
export type AnalyticalApprovalStatus = 'PENDING_APPROVAL' | 'APPROVED' | 'REJECTED' | 'INVALIDATED';
export type AnalyticalGenerationStatus = 'GENERATED' | 'GENERATED_WITH_WARNINGS' | 'BLOCKED' | 'FAILED';
export type AnalyticalValidationStatus = 'STATIC_VALIDATION_PASSED' | 'STATIC_VALIDATION_FAILED' | 'NOT_RUN';
export type AnalyticalArtifactLayer = 'ALL' | 'CUBE' | 'CONSUMPTION';

export interface AnalyticalSourceView {
  cds_view_name: string;
  alias: string;
  role: 'PRIMARY' | 'JOINED' | 'ASSOCIATED' | 'MASTER_DATA' | 'TEXT' | 'UNION_BRANCH';
  vdm_layer?: string | null;
  is_parameterized: boolean;
  parameters: string[];
  parameter_types?: Record<string, string>;
  verification_status: MetadataVerificationStatus;
}

export interface AnalyticalFieldRef {
  field_name: string;
  source_cds_view: string;
  source_field: string;
  data_type: string;
  is_key: boolean;
  semantic_role: string;
  currency_reference?: string | null;
  quantity_reference?: string | null;
  foreign_key_association?: string | null;
  text_association?: string | null;
  label?: string;
  source_requirement_id?: string | null;
  verification_status: MetadataVerificationStatus;
}

export interface AnalyticalMeasureSpec {
  field_name: string;
  source_cds_view?: string | null;
  source_field?: string | null;
  data_type: string;
  aggregation_behavior: string;
  aggregation_default: '#SUM' | '#MIN' | '#MAX' | '#NONE' | '#FORMULA' | '#COUNT_DISTINCT';
  measure_category: string;
  currency_reference?: string | null;
  quantity_reference?: string | null;
  expression?: string | null;
  is_calculated: boolean;
  formula_id?: string | null;
  label?: string;
  source_requirement_id?: string | null;
  verification_status: MetadataVerificationStatus;
}

export interface AnalyticalJoinSpec {
  source_cds_view: string;
  target_cds_view: string;
  alias: string;
  join_type: 'INNER' | 'LEFT OUTER' | 'LEFT OUTER TO ONE' | 'RIGHT OUTER' | 'CROSS';
  on_condition: string;
  source_fields: string[];
  target_fields: string[];
  cardinality: string;
  verified: boolean;
  fanout_risk: 'NONE' | 'LOW' | 'MEDIUM' | 'HIGH' | 'UNKNOWN';
}

export interface AnalyticalAssociationSpec {
  name: string;
  source_cds_view: string;
  target_cds_view: string;
  cardinality: string;
  on_condition: string;
  expose: boolean;
  verified_target: boolean;
}

export interface AnalyticalParameterSpec {
  name: string;
  data_type: string;
  purpose?: string;
  default_value?: string | null;
  source_mappings?: Record<string, string>;
}

export interface AnalyticalFormulaIR {
  formula_id: string;
  alias: string;
  operation: 'SAFE_DIVIDE' | 'RATIO' | 'PERCENTAGE' | 'SUBTRACT' | 'VARIANCE' | 'DISTINCT_COUNT' | 'SNAPSHOT' | 'CUSTOM';
  numerator: string;
  denominator?: string;
  calculation_phase: 'ROW_LEVEL' | 'POST_AGGREGATION';
  result_semantics: 'DIMENSIONLESS' | 'AMOUNT' | 'QUANTITY' | 'COUNT' | 'DATE';
  currency_reference?: string | null;
  unit_reference?: string | null;
  numerator_is_currency?: boolean;
  denominator_is_currency?: boolean;
  required_parameters?: string[];
  source_requirement_id?: string | null;
}

export interface ConsumptionQuerySpec {
  query_name: string;
  query_type: AnalyticalQueryType;
  expose_dimensions: string[];
  expose_measures: string[];
  kpi_formulas: AnalyticalFormulaIR[];
  default_filters: string[];
  parameters: AnalyticalParameterSpec[];
  sac_live_ina_ready: boolean;
}

export interface AnalyticalModel {
  model_id: string;
  cube_name: string;
  business_domain: string;
  business_objective: string;
  sap_release: string;
  cube_grain: string;
  source_views: AnalyticalSourceView[];
  keys: AnalyticalFieldRef[];
  dimensions: AnalyticalFieldRef[];
  currency_references: AnalyticalFieldRef[];
  quantity_references: AnalyticalFieldRef[];
  measures: AnalyticalMeasureSpec[];
  formulas: AnalyticalFormulaIR[];
  joins: AnalyticalJoinSpec[];
  associations: AnalyticalAssociationSpec[];
  parameters: AnalyticalParameterSpec[];
  consumption_query?: ConsumptionQuerySpec | null;
  authorization_check: AnalyticalAuthCheck;
  dcl_required: boolean;
  source_requirement_ids: string[];
  analytical_requirements?: Array<Record<string, unknown>>;
}

export interface AnalyticalPlanRequest {
  requirement_id?: string | null;
  requirement_analysis?: RequirementAnalysisResult | null;
  discovered_views: CDSViewMetadata[];
  sap_release?: string;
  desired_cube_name?: string;
  desired_query_name?: string;
  query_type?: AnalyticalQueryType;
  discovery_scores?: Record<string, number>;
  discovery_evidence?: Record<string, string[]>;
  ddic_foreign_keys?: Array<Record<string, unknown>>;
  extra_formulas?: AnalyticalFormulaIR[];
  authorization_check?: AnalyticalAuthCheck;
}

export interface AnalyticalPlanApprovalSummary {
  approval_id: string;
  model_version: number;
  plan_hash: string;
  action: AnalyticalApprovalAction | string;
  status: AnalyticalApprovalStatus | string;
  reviewer: string;
  reviewer_identity_verified: boolean;
  identity_source: string;
  comment?: string | null;
  reason?: string | null;
  decided_at: string;
}

export interface AnalyticalEvidenceSummaryItem {
  cds_view_name: string;
  evidence_source: string;
  verification_status: string;
  live_adt_verified: boolean;
}

export interface AnalyticalEvidenceSummary {
  source_views: AnalyticalEvidenceSummaryItem[];
  live_adt_verified_count: number;
  local_or_unverified_count: number;
  all_live_adt_verified: boolean;
  uses_local_metadata: boolean;
  disclaimer: string;
}

export interface AnalyticalPlanResponse {
  plan_id: string;
  model_version: number;
  plan_hash: string;
  sap_release: string;
  planner_status: string;
  approval_status: AnalyticalApprovalStatus | string;
  requires_human_approval: boolean;
  requirement_id?: string | null;
  analytical_model: AnalyticalModel;
  model_validation?: { valid: boolean; errors: string[]; warnings: string[] } | null;
  adapter_bundle?: {
    domain?: string;
    business_objective?: string;
    field_mappings?: Array<Record<string, unknown>>;
    unresolved_fields?: Array<Record<string, unknown>>;
    source_views?: Array<Record<string, unknown>>;
  } | null;
  field_classifications: Array<Record<string, unknown>>;
  relationship_report: {
    nodes?: string[];
    relationships?: Array<Record<string, unknown>>;
    disconnected_views?: string[];
    ambiguous_paths?: Array<Record<string, unknown>>;
    warnings?: string[];
    requires_validation?: boolean;
  };
  association_closure: {
    resolved_associations?: Array<Record<string, unknown>>;
    missing_targets?: Array<Record<string, string>>;
    required_missing_targets?: Array<Record<string, string>>;
    optional_missing_targets?: Array<Record<string, string>>;
    self_associations?: Array<Record<string, string>>;
    cycles?: string[][];
    unsafe_to_many?: Array<Record<string, string>>;
    warnings?: string[];
    blocking_errors?: string[];
    max_depth_applied?: number;
  };
  grain_report: {
    proposed_grain?: string;
    integration_strategy?: string;
    grain_evidence?: string[];
    cardinality_confidence?: string;
    data_uniqueness_verified?: boolean;
    fanout_risks?: Array<Record<string, unknown>>;
    union_assessment?: Record<string, unknown> | null;
    warnings?: string[];
    blocking_errors?: string[];
    requires_validation?: boolean;
  };
  formula_checks: Array<{
    formula_id: string;
    alias: string;
    compatible: boolean;
    strategy?: string;
    target_layer?: string;
    errors?: string[];
    warnings?: string[];
    missing_operands?: string[];
    candidate_operands?: Record<string, string[]>;
    missing_parameters?: string[];
  }>;
  parameter_errors: string[];
  unresolved_fields: Array<{
    requested_field?: string;
    semantic_type?: string;
    reason?: string;
    verification_status?: MetadataVerificationStatus;
  }>;
  blocking_reasons: string[];
  warnings: string[];
  evidence_summary?: AnalyticalEvidenceSummary;
  latest_approval?: AnalyticalPlanApprovalSummary | null;
  created_at?: string | null;
}

// ============================================================================
// Slice 3F.3 / Slice 3G: Requirement Coverage, Recommendations & Recalculation
// Mirrors backend Pydantic models in
// src/services/analytical_cds_generation/planning/requirement_coverage.py and
// src/api/routes/analytical_cds.py verbatim.
// ============================================================================

export type CoverageStatus =
  | 'COMPLETE'
  | 'PARTIALLY_COVERED'
  | 'MISSING_FIELDS'
  | 'MISSING_PARAMETERS'
  | 'REQUIRES_VALIDATION'
  | 'UNMAPPED';

export type FieldMatchType =
  | 'EXACT_METADATA_MATCH'
  | 'SEMANTIC_CONCEPT_MATCH'
  | 'CANDIDATE_REQUIRES_VALIDATION'
  | 'UNRESOLVED';

export interface OperandGap {
  operand_role: string;
  description: string;
  required: boolean;
  available_fields: string[];
  ambiguous_candidates: string[];
  evidence: string[];
  satisfied: boolean;
}

export interface CandidateViewRelationshipEval {
  candidate_view: string;
  relationship_count: number;
  relationships: Array<Record<string, unknown>>;
  integration_strategy: string;
  grain_compatible: boolean;
  has_to_many_risk: boolean;
  has_language_text_risk: boolean;
  has_fact_to_fact_risk: boolean;
  has_measure_duplication_risk: boolean;
  has_cycle_risk: boolean;
  fanout_risks: Array<Record<string, unknown>>;
  warnings: string[];
  blocking_errors: string[];
  status: string;
}

export interface RecommendedCDSView {
  cds_view_name: string;
  description: string;
  layer: string;
  matching_fields: Array<{
    field_name: string;
    data_type: string;
    field_label: string;
    is_key: boolean;
    match_type: string;
    matched_operand: string;
  }>;
  missing_operands_addressed: string[];
  kpis_helped: string[];
  match_type: FieldMatchType;
  match_score: number;
  score_breakdown: Record<string, number>;
  evidence_source: string;
  verification_status: MetadataVerificationStatus;
  live_adt_verified: boolean;
  relevant_associations: Array<{
    name: string;
    target_entity: string;
    cardinality: string;
    on_condition: string;
  }>;
  relationship_evaluation?: CandidateViewRelationshipEval | null;
  explanation: string;
  warnings: string[];
  auto_added: boolean;
}

export interface KPICoverageReport {
  kpi_name: string;
  formula_id: string;
  formula_status: string;
  business_definition: string;
  can_compile: boolean;
  required_operands: string[];
  available_operands: string[];
  missing_operands: string[];
  operand_details: OperandGap[];
  required_parameters: string[];
  missing_parameters: string[];
  parameter_completeness: string;
  candidate_views: string[];
  recommended_views: string[];
  relationship_completeness: string;
  currency_unit_compatibility: string;
  grain_compatibility: string;
  coverage_status: CoverageStatus;
  notes: string[];
}

export interface ModelReadinessSummary {
  readiness_status: 'READY_FOR_REVIEW' | 'REQUIRES_ADDITIONAL_VIEWS' | 'REQUIRES_VALIDATION' | 'BLOCKED' | string;
  total_kpis: number;
  complete_kpis: number;
  partially_covered_kpis: number;
  missing_field_kpis: number;
  missing_parameter_kpis: number;
  requires_validation_kpis: number;
  unmapped_kpis: number;
  total_unresolved_fields: number;
  recommended_additional_view_count: number;
  has_blocking_issues: boolean;
  all_live_adt_verified: boolean;
  uses_local_metadata: boolean;
  ready_for_approval: boolean;
  summary: string;
}

export interface RequirementCoverageReport {
  plan_id?: string | null;
  model_version: number;
  sap_release: string;
  selected_views: string[];
  kpi_coverage: KPICoverageReport[];
  missing_operands_summary: string[];
  recommended_views: RecommendedCDSView[];
  relationship_evidence: CandidateViewRelationshipEval[];
  evidence_summary: AnalyticalEvidenceSummary | Record<string, unknown>;
  readiness: ModelReadinessSummary;
  auto_added_views: string[];
  user_selection_required: boolean;
  warnings: string[];
}

export interface AnalyticalPlanRecalculateRequest {
  selected_additional_views: string[];
  rejected_views?: string[];
  additional_discovered_views?: CDSViewMetadata[];
  requirement_analysis?: RequirementAnalysisResult;
  desired_cube_name?: string;
  desired_query_name?: string;
  extra_formulas?: AnalyticalFormulaIR[];
}

export interface AnalyticalPlanRecalculateResponse extends AnalyticalPlanResponse {
  previous_plan_id: string;
  previous_model_version: number;
  previous_plan_hash: string;
  previous_approval_invalidated: boolean;
  selected_additional_views: string[];
  rejected_views: string[];
}

export interface AnalyticalPlanApprovalRequest {
  action: AnalyticalApprovalAction;
  expected_hash: string;
  model_version: number;
  reviewer: string;
  comment?: string;
  reason?: string;
}

export interface AnalyticalPlanApprovalResponse {
  approval_id: string;
  plan_id: string;
  model_version: number;
  plan_hash: string;
  action: AnalyticalApprovalAction | string;
  status: AnalyticalApprovalStatus | string;
  reviewer: string;
  reviewer_identity_verified: boolean;
  identity_source: string;
  identity_notice: string;
  comment?: string | null;
  reason?: string | null;
  decided_at: string;
}

export interface AnalyticalGenerateRequest {
  existing_sql_view_names?: string[];
  check_catalog_sql_names?: boolean;
}

export interface FormulaPlacementEntry {
  formula_id: string;
  alias: string;
  calculation_phase: string;
  target_layer: string;
  strategy: string;
  compiled: boolean;
  expression_preview: string;
  errors: string[];
  warnings: string[];
}

export interface ParameterPropagationEntry {
  parameter_name: string;
  data_type: string;
  declared_in_cube: boolean;
  declared_in_consumption: boolean;
  forwarded_sources: Record<string, string>;
  valid: boolean;
  note: string;
}

export interface SACReadinessReport {
  design_ready: boolean;
  query_type: string;
  has_dimensions: boolean;
  has_measures: boolean;
  currency_unit_semantics_complete: boolean;
  analytical_query_annotations_present: boolean;
  labels_present: boolean;
  parameters_forwarded: boolean;
  aggregation_semantics_safe: boolean;
  activation_performed: boolean;
  sac_connection_tested: boolean;
  findings: string[];
  disclaimer: string;
}

export interface GeneratedCDSArtifact {
  entity_name: string;
  layer: 'CUBE' | 'CONSUMPTION';
  entity_type: string;
  sap_release: string;
  source_objects: string[];
  ddl_source: string;
  source_hash: string;
  template_ids_used: string[];
  annotations_used: string[];
  projected_elements: string[];
  parameters_declared: string[];
  parameters_forwarded: Record<string, string>;
  formulas_compiled: string[];
  helper_elements: string[];
  authorization_check: string;
  sap_activated: boolean;
}

export interface AnalyticalGenerationResultResponse {
  result_id: string;
  plan_id: string;
  approval_id?: string | null;
  model_version: number;
  approved_model_hash: string;
  sap_release: string;
  generation_status: AnalyticalGenerationStatus;
  cube_success?: boolean | null;
  consumption_success?: boolean | null;
  validation_status: AnalyticalValidationStatus;
  validation_valid: boolean;
  checks_performed: number;
  validation_errors: string[];
  validation_warnings: string[];
  formula_placement_report: FormulaPlacementEntry[];
  parameter_propagation_report: ParameterPropagationEntry[];
  sac_readiness: SACReadinessReport;
  activation_status: string;
  sap_adt_syntax_check_performed: boolean;
  sac_connection_tested: boolean;
  cube_cds_name: string;
  consumption_cds_name: string;
  warnings: string[];
  errors: string[];
  metadata: Record<string, unknown>;
  created_at?: string | null;
}

export interface AnalyticalArtifactsResponse {
  result_id: string;
  plan_id: string;
  model_version: number;
  approved_model_hash: string;
  sap_release: string;
  generation_status: AnalyticalGenerationStatus;
  validation_status: AnalyticalValidationStatus;
  requested_layer: AnalyticalArtifactLayer;
  cube_cds_name?: string | null;
  cube_ddl_source?: string | null;
  cube_artifact?: GeneratedCDSArtifact | null;
  consumption_cds_name?: string | null;
  consumption_ddl_source?: string | null;
  consumption_artifact?: GeneratedCDSArtifact | null;
  formula_placement_report: FormulaPlacementEntry[];
  warnings: string[];
  activation_status: string;
  sap_adt_syntax_check_performed: boolean;
  sac_connection_tested: boolean;
}

export interface CDSMetadataResolutionResponse {
  view_name: string;
  metadata: CDSViewMetadata;
  resolution_source: 'LOCAL_DDL_SOURCE' | 'LOCAL_SQLITE_INDEX' | 'LIVE_SAP_ADT';
  completeness: 'COMPLETE_DDL' | 'INDEXED_PARTIAL' | 'INCOMPLETE';
  verified_against_live_adt: boolean;
  has_ddl_source: boolean;
  field_count: number;
  association_count: number;
  parameter_count: number;
  warnings: string[];
}

export interface SharedAnalyticalContext {
  requirementText: string;
  selectedDomains: string[];
  requirementAnalysis: RequirementAnalysisResult | null;
  candidates: CDSCandidate[];
  discoveryScores: Record<string, number>;
  discoveryEvidence: Record<string, string[]>;
}
